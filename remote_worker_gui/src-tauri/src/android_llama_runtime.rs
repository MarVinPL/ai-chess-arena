//! In-process GGUF model lifetime using a pinned Android llama.cpp shim.
//!
//! Not a Tauri command. Must only be called by a trusted coordinator after
//! an authenticated assignment, approved digest and STOP/ACK check. No
//! auto-dispatch, token generation, or cache eviction is enabled here.
//! A tracked file descriptor is held until the native model has been freed.
#![cfg(target_os = "android")]

use crate::android_embedded_llama::{
    native_library_dir, probe_embedded_llama_library,
};
use crate::android_resource_gate::{Operation, platform::Gate};
use crate::android_model_runtime_guard::{open_verified_session_cancellable, ModelSession};
use crate::native_bridge_loader::{open_library, LoadErrors, NativeLibrary};
use std::ffi::CString;
use std::marker::PhantomData;
use std::os::fd::AsRawFd;
use std::os::raw::{c_char, c_int};
type OpenModel = unsafe extern "C" fn(*const c_char) -> c_int;
type CloseModel = unsafe extern "C" fn();
type IsModelOpen = unsafe extern "C" fn() -> c_int;
type GenerateLegal = unsafe extern "C" fn(*const c_char, c_int, c_int, *const c_char, c_int, *mut c_char, c_int, *mut u64, c_int) -> c_int;

const BRIDGE_LIBRARY: &str = "libarena_llama_bridge.so";
/// The bridge produced no answer at all, as opposed to an answer that is not a legal move.
pub(crate) const GENERATION_FAILED: &str = "Wbudowany silnik nie wygenerował ruchu";

fn bridge_library_path() -> Result<std::path::PathBuf, String> {
    Ok(native_library_dir()?.join(BRIDGE_LIBRARY))
}

/// A future embedded inference session owns the native model AND verified
/// file descriptor, never a user-picked path. The Drop order is explicit:
/// unload the C++ model before releasing the verified cache reference.
pub(crate) struct EmbeddedLlamaModel {
    close: CloseModel,
    is_open: IsModelOpen,
    generate: GenerateLegal,
    _lib: NativeLibrary,
    _verified_file: ModelSession,
    _not_send: PhantomData<*mut ()>,
}

impl EmbeddedLlamaModel {
    pub(crate) fn observe_runtime(&self) -> Option<crate::android_runtime_observation::NativeObservation> {
        native_observation(&self._lib)
    }

    /// Internal experimental token generation; no dispatch, no remote
    /// authorization, and no chess move is accepted without a legal-list
    /// membership check.
    pub(crate) fn propose_uci(
        &self, fen: &str, legal_moves: &[String], max_tokens: u64,
    ) -> Result<(String, crate::android_model_lifecycle::NativeMeasurements), String> {
        if !self.is_open() || fen.len() > 120 || fen.split(' ').count() != 6 ||
           !fen.bytes().all(|b| b.is_ascii_alphanumeric() ||
              matches!(b, b'/' | b' ' | b'-')) ||
           legal_moves.is_empty() || legal_moves.len() > 256 || max_tokens == 0 {
            return Err("Nieprawidłowa pozycja lub lista ruchów".into());
        }
        for mv in legal_moves {
            crate::android_local_llama::parse_exact_uci_answer(mv)?;
        }
        let prompt = format!(
            "You are playing chess. Output only ONE move from the legal list in UCI notation. \
FEN: {fen}\nLegal UCI moves: {}\nUCI:",
            legal_moves.join(", "),
        );
        if prompt.len() > 8192 {
            return Err("Zbyt długi prompt do silnika".into());
        }
        let input = CString::new(prompt)
            .map_err(|_| "Nieprawidłowy prompt")?;
        // The bridge lets the model choose only among these moves.
        let allowed = CString::new(legal_moves.join(" "))
            .map_err(|_| "Nieprawidłowa lista ruchów")?;
        let mut output = [0u8; 128];
        let mut raw = [0u64; 9];
        let written = unsafe {
            (self.generate)(input.as_ptr(), input.as_bytes().len() as c_int,
                            max_tokens.min(16) as c_int,
                            allowed.as_ptr(), allowed.as_bytes().len() as c_int,
                            output.as_mut_ptr().cast(), output.len() as c_int, raw.as_mut_ptr(), raw.len() as c_int)
        };
        if written < 0 || written as usize >= output.len() {
            return Err(GENERATION_FAILED.into());
        }
        let text = std::str::from_utf8(&output[..written as usize])
            .map_err(|_| "Niewłaściwy kod UTF-8 modelu")?;
        let proposed = crate::android_local_llama::parse_exact_uci_answer(text)?;
        if !legal_moves.iter().any(|mv| mv == &proposed) {
            return Err("Ruch jest poza listą legalnych ruchów Areny".into());
        }
        let metrics = crate::android_model_lifecycle::NativeMeasurements::from_native(raw, max_tokens.min(16))?;
        Ok((proposed, metrics))
    }

    /// The bridge forgets it when the model closes.
    pub(crate) fn set_threads(&self, threads: u32) -> Result<(), String> {
        let set: unsafe extern "C" fn(c_int) -> c_int = unsafe {
            std::mem::transmute(self._lib.symbol(c"arena_llama_threads_v1")?)
        };
        if unsafe { set(threads as c_int) } != 0 { return Err("Nieprawidłowa liczba wątków".into()); }
        Ok(())
    }

    pub(crate) fn benchmark(&self) -> Result<crate::android_model_lifecycle::NativeMeasurements, String> {
        if !self.is_open() { return Err("Benchmark model not open".into()); }
        let measure: unsafe extern "C" fn(*mut u64, c_int) -> c_int = unsafe {
            std::mem::transmute(self._lib.symbol(c"arena_llama_benchmark_v1")?)
        };
        let mut raw = [0u64; 9];
        if unsafe { measure(raw.as_mut_ptr(), raw.len() as c_int) } != 0 {
            return Err("Native benchmark failed".into());
        }
        crate::android_model_lifecycle::NativeMeasurements::from_native(raw, 32)
    }

    #[allow(dead_code)]
    pub(crate) fn is_open(&self) -> bool {
        unsafe { (self.is_open)() == 1 }
    }
}

impl Drop for EmbeddedLlamaModel {
    fn drop(&mut self) {
        // Inference contexts must be destroyed BEFORE this model is dropped.
        unsafe { (self.close)(); }
        // NativeLibrary and ModelSession are dropped afterwards by Rust.
    }
}

/// Pin the bridge while the owner thread starts, loads, generates and joins.
pub(crate) struct EngineControl {
    stop: unsafe extern "C" fn() -> c_int,
    _library: NativeLibrary,
    phase: unsafe extern "C" fn() -> c_int,
    quiesced: unsafe extern "C" fn() -> c_int,
}

impl EngineControl {
    pub(crate) fn begin(_permit: &crate::android_local_llama::LocalGenerationPermit) -> Result<Self, String> {
        let library = open_control_bridge()?;
        let begin: unsafe extern "C" fn() -> c_int = unsafe {
            std::mem::transmute(library.symbol(c"arena_llama_begin_session")?)
        };
        let stop = unsafe { std::mem::transmute(library.symbol(c"arena_llama_request_stop")?) };
        let phase = unsafe { std::mem::transmute(library.symbol(c"arena_llama_runtime_phase")?) };
        let quiesced = unsafe { std::mem::transmute(library.symbol(c"arena_llama_inference_quiesced")?) };
        if unsafe { begin() } != 0 {
            crate::android_local_llama::fence_uncertain_native_cleanup();
            return Err("Wbudowany silnik nadal ma otwarty model GGUF".into());
        }
        Ok(Self { stop, phase, quiesced, _library: library })
    }

    pub(crate) fn stop(&self) -> Result<(), String> {
        if unsafe { (self.stop)() } != 0 {
            return Err("Nie udało się zgłosić STOP do natywnego silnika".into());
        }
        Ok(())
    }

    // Only the pinned bridge used by this owner may attest local cleanup.
    // After join, latch STOP idempotently even if loading failed before
    // creating a model. This is not a coordinator STOP acknowledgment.
    pub(crate) fn confirm_quiescence(&self) -> Result<(), String> {
        let result = self.stop().and_then(|_| {
            crate::android_native_executor::require_quiescence(Ok(unsafe {
                (self.phase)() == 0 && (self.quiesced)() == 1
            }))
        });
        if result.is_err() {
            crate::android_local_llama::fence_uncertain_native_cleanup();
        }
        result
    }
}

impl Drop for EngineControl {
    fn drop(&mut self) {
        // Owner must already be joined. Keep fail-closed cleanup even on
        // cancellation, coordinator error, or failed thread startup.
        let _ = self.confirm_quiescence();
    }
}

/// Check local quiescence only. A trusted coordinator must ALSO validate the
/// exact STOP request, lease fencing, checkpoint and native task ownership.
#[allow(dead_code)]
pub(crate) fn embedded_inference_quiesced() -> Result<bool, String> {
    let lib = open_control_bridge()?;
    let check: unsafe extern "C" fn() -> c_int = unsafe {
        std::mem::transmute(lib.symbol(c"arena_llama_inference_quiesced")?)
    };
    Ok(unsafe { check() } == 1)
}

fn open_control_bridge() -> Result<NativeLibrary, String> {
    open_library(&bridge_library_path()?, &LoadErrors {
        missing: "Brak natywnego mostu llama.cpp",
        invalid: "Nieprawidłowy natywny most llama.cpp",
        bad_path: "Nieprawidłowa ścieżka mostu",
        unavailable: "Natywny most llama.cpp jest niedostępny",
    })
}

/// Read the local bridge phase without locking or altering the active model.
fn native_observation(library: &NativeLibrary) -> Option<crate::android_runtime_observation::NativeObservation> {
    let read: unsafe extern "C" fn(*mut u64, c_int) -> c_int = unsafe {
        std::mem::transmute(library.symbol(c"arena_llama_runtime_observation_v1").ok()?)
    };
    let mut raw = [0u64; 9];
    if unsafe { read(raw.as_mut_ptr(), raw.len() as c_int) } != 0 { return None; }
    let identity: Option<String> = (|| {
        let get: unsafe extern "C" fn() -> *const c_char = unsafe {
            std::mem::transmute(library.symbol(c"arena_llama_build_identity_v1").ok()?)
        };
        let ptr = unsafe { get() };
        if ptr.is_null() { return None; }
        // App-owned symbol returns a static, terminated ASCII string. Bound
        // the read to the exact expected length (plus NUL), no path or pointer
        // is exposed to the WebView.
        let mut bytes = Vec::with_capacity(105);
        for i in 0..=105 {
            let b = unsafe { *ptr.add(i) } as u8;
            if b == 0 { return String::from_utf8(bytes).ok(); }
            bytes.push(b);
        }
        None
    })();
    crate::android_runtime_observation::NativeObservation::from_bridge(raw, identity.as_deref())
}

pub(crate) fn observed_native_runtime() -> Option<crate::android_runtime_observation::NativeObservation> {
    let library = open_control_bridge().ok()?;
    native_observation(&library)
}

pub(crate) fn observed_runtime_phase() -> Result<&'static str, String> {
    let library = open_control_bridge()?;
    let query: unsafe extern "C" fn() -> c_int = unsafe {
        std::mem::transmute(library.symbol(c"arena_llama_runtime_phase")?)
    };
    match unsafe { query() } {
        0 => Ok("no_model"),
        1 => Ok("loading"),
        2 => Ok("loaded"),
        3 => Ok("generating"),
        4 => Ok("unloading"),
        _ => Err("Nieznany stan natywnego silnika".into()),
    }
}

/// Measured on the phone with the speed test: 4 threads took 2.3 s per move,
/// 6 took 2.4 s and 2 took 4.1 s.
pub(crate) const ARENA_THREADS: u32 = 4;

/// Synchronous/possibly expensive: never call from Android UI thread.
/// Caller must retain this object for the *entire* inference lifetime.
#[allow(dead_code)]
pub(crate) fn load_verified_embedded_model(
    digest: &str,
    expected_size: u64,
    cancelled: impl Fn() -> bool,
    gate: &mut Gate,
) -> Result<EmbeddedLlamaModel, String> {
    // A submitted Android installation outlives the temporary update gate.
    // Persisted journals block native models across app restarts and while
    // PackageInstaller is waiting for user consent.
    if crate::android_update_recovery::load_pending()?.is_some()
        || crate::android_update_install_journal::load()?.is_some() {
        return Err("Aktualizacja APK blokuje uruchomienie modelu".into());
    }
    // #295 practical path: small model + free RAM checked before start.
    gate.plan_model(expected_size)?;
    gate.storage(0)?;
    gate.verify(Operation::Load, true)?;
    probe_embedded_llama_library()?;
    let root = crate::android_model_quic::android_gguf_cache_root()?;
    let verified = open_verified_session_cancellable(&root, digest, expected_size, &cancelled)?;
    // Reopen the verified inode, even if the digest path was replaced.
    let raw_path = CString::new(format!("/proc/self/fd/{}", verified.file.as_raw_fd()))
        .map_err(|_| "Nieprawidłowa ścieżka GGUF".to_owned())?;
    let lib = open_library(&bridge_library_path()?, &LoadErrors {
        missing: "APK nie zawiera natywnego mostu llama.cpp",
        invalid: "Niezaufana biblioteka mostu llama.cpp",
        bad_path: "Nieprawidłowy katalog natywny",
        unavailable: "Nie można załadować natywnego mostu llama.cpp",
    })?;
    let open: OpenModel = unsafe {
        std::mem::transmute(lib.symbol(c"arena_llama_model_open")?)
    };
    let open_fd: unsafe extern "C" fn(c_int) -> c_int = unsafe {
        std::mem::transmute(lib.symbol(c"arena_llama_model_open_fd")?)
    };
    let close: CloseModel = unsafe {
        std::mem::transmute(lib.symbol(c"arena_llama_model_close")?)
    };
    let is_open: IsModelOpen = unsafe {
        std::mem::transmute(lib.symbol(c"arena_llama_model_is_open")?)
    };
    let generate: GenerateLegal = unsafe {
        std::mem::transmute(lib.symbol(c"arena_llama_generate_legal_v1")?)
    };
    // Require a virgin, single-owner model before starting a new one.
    if unsafe { is_open() } != 0 {
        return Err("Wbudowany silnik ma już otwarty model GGUF".into());
    }
    gate.storage(0)?;
    gate.verify(Operation::Load, true)?;
    if cancelled() { return Err("GGUF loading cancelled".into()); }
    let status = if verified.shared {
        unsafe { open_fd(verified.file.as_raw_fd()) }
    } else {
        unsafe { open(raw_path.as_ptr()) }
    };
    if status != 0 {
        return Err("Wbudowany silnik nie załadował modelu GGUF".into());
    }
    gate.mark_model_loaded();
    let model = EmbeddedLlamaModel {
        close, is_open, generate, _lib: lib, _verified_file: verified,
        _not_send: PhantomData,
    };
    // The bridge defaults to ARENA_THREADS; a lower limit of the person means 2.
    if !gate.allows_threads(ARENA_THREADS) {
        model.set_threads(2)?;
    }
    Ok(model)
}

// Manual resource operation only. No inference dispatch, receipt or hold release.
pub(crate) async fn run_reserved_benchmark(base: String, worker: String)
    -> Result<serde_json::Value, String> {
    crate::require_manual_native_benchmark()?;
    use crate::android_model_lifecycle::PreparationReauthorization;
    use crate::android_update_coordinator::{fetch_resource_reservation, system_unix_ms};
    use crate::android_model_quic::check_local_resource_clearance;
    use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
    use std::time::{Duration, Instant};
    let permit = crate::android_local_llama::acquire_native_generation()?;
    let credential = crate::credential_use_permit()?;
    let hold = fetch_resource_reservation(&base, &worker, None).await?
        .ok_or("Missing benchmark reservation")?;
    check_local_resource_clearance()?;
    let model = hold.reserved_operation_gate("benchmark", system_unix_ms()?, true)?;
    let runtime = tokio::runtime::Handle::current();
    let cancelled = Arc::new(AtomicBool::new(false));
    struct CancelOnDrop(Arc<AtomicBool>);
    impl Drop for CancelOnDrop {
        fn drop(&mut self) { self.0.store(true, Ordering::Release); }
    }
    let _waiter = CancelOnDrop(cancelled.clone());
    tauri::async_runtime::spawn_blocking(move || {
        let _credential = credential;
        let deadline = Instant::now() + Duration::from_secs(120);
        let mut auth = PreparationReauthorization::new(hold.clone());
        let mut check = |force| {
            if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
                return Err("Benchmark cancelled or timed out".into());
            }
            auth.check_reserved("benchmark", force, Instant::now(), |expected| {
                runtime.block_on(async {
                    tokio::time::timeout_at(deadline.min(Instant::now() + Duration::from_secs(5)).into(),
                        fetch_resource_reservation(&base, &worker, Some(expected)))
                        .await.map_err(|_| "Benchmark authorization timeout".to_owned())??
                        .ok_or_else(|| "Benchmark reservation absent".to_owned())
                })
            }, check_local_resource_clearance, system_unix_ms)
        };
        check(true)?;
        let control = EngineControl::begin(&permit)?;
        let stop = Arc::new(AtomicBool::new(false));
        let owner_stop = stop.clone();
        let owner_cancel = cancelled.clone();
        let (ready_tx, ready_rx) = std::sync::mpsc::sync_channel::<()>(1);
        let (go_tx, go_rx) = std::sync::mpsc::sync_channel::<()>(1);
        let observations = crate::android_model_lifecycle::OwnerObservations::default();
        let measurement_session = crate::android_model_lifecycle::MeasurementSession::new(&model).ok();
        let mut observation_scope = crate::android_runtime_observation::LocalOwnerObservationScope::new(
            measurement_session.as_ref(), observations.clone());
        let owner_observations = observations.clone();
        let owner = std::thread::Builder::new().name("arena-benchmark".into()).spawn(move || {
            let interrupted = || {
                let requested = owner_stop.load(Ordering::Acquire)
                    || owner_cancel.load(Ordering::Acquire) || Instant::now() >= deadline;
                if requested {
                    owner_observations.mark_outcome(crate::android_model_lifecycle::OwnerOutcome::Cancelled);
                }
                requested
            };
            let mut gate = Gate::new()?;
            gate.plan_model(model.size_bytes)?;
            gate.verify(Operation::Benchmark, true)?;
            let load_started = Instant::now();
            let engine = load_verified_embedded_model(&model.sha256, model.size_bytes, interrupted, &mut gate)?;
            owner_observations.loaded(load_started);
            let engine = crate::android_model_lifecycle::ObservedOwner::new(engine, owner_observations.clone());
            if interrupted() { return Err("Benchmark cancelled".into()); }
            ready_tx.send(()).map_err(|_| "Benchmark supervisor gone")?;
            loop {
                if interrupted() { return Err("Benchmark cancelled".into()); }
                match go_rx.recv_timeout(Duration::from_millis(50)) {
                    Ok(()) => break,
                    Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
                    Err(_) => return Err("Benchmark authorization absent".into()),
                }
            }
            if interrupted() { return Err("Benchmark cancelled".into()); }
            let session = match measurement_session {
                Some(session) => session,
                None => crate::android_model_lifecycle::MeasurementSession::new(&model)?,
            };
            gate.storage(0)?;
            gate.verify(Operation::Benchmark, true)?;
            let metrics = engine.benchmark()?;
            let native = engine.observe_runtime();
            let resources = crate::android_resource_snapshot::sample(true, true).ok().flatten();
            drop(engine);
            let mut sample = session.sample("chess_fixed_v1", 32, metrics)?;
            sample.observe_owner(owner_observations.snapshot(), resources);
            sample.observe_native(native);
            Ok::<_, String>(sample)
        }).map_err(|_| "Cannot start benchmark owner")?;
        let signal = || {
            stop.store(true, Ordering::Release);
            control.stop()
        };
        let mut authorized = false;
        let joined = crate::android_native_executor::join_resource_owner(owner, &observations, &signal, || {
                if !authorized && ready_rx.try_recv().is_ok() {
                    check(true)?;
                    go_tx.send(()).map_err(|_| "Benchmark owner gone")?;
                    authorized = true;
                } else { check(false)?; }
                Ok(())
        });
        observation_scope.complete(joined.as_ref().ok().and_then(|sample| sample.as_ref().ok()));
        control.confirm_quiescence()?;
        // The model guard was retained through native destruction. Confirm no
        // managed sessions remain and block GC/open races until return.
        let _gate = crate::android_model_runtime_guard::begin_exclusive_update()?;
        let metrics = joined??;
        check(true)?;
        Ok(serde_json::json!({"state": "benchmark_local_hold_retained", "metrics": metrics,
            "reservation_id": hold.id(), "workload": "chess_fixed_v1"}))
    }).await.map_err(|_| "Benchmark supervisor failed".to_owned())?
}
