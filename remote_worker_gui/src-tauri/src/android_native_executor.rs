//! Private v4 execution lifecycle. The dispatch admission and result submission
//! gates belong to the coordinator. Only the closed-by-default native route
//! in the existing worker command may enter this executor.
use crate::android_update_coordinator::StopInstruction;
use sha2::{Digest, Sha256};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

// Deliberate source-level opt-in; no IPC or remote switch.
pub(crate) const NATIVE_DISPATCH_ENABLED: bool = true;
// Activation requires a production supervisor that owns the actual executor.
pub(crate) const SUPERVISOR_HANDOFF_ENABLED: bool = false;
// #869: v5 nord jobs. Arena sends them only with ARENA_NORD_DISPATCH_ENABLED=1
// and only to a phone that announced nord, which the person chooses in the app.
pub(crate) const NORD_DISPATCH_ENABLED: bool = true;

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum DispatchRoute {
    Legacy,
    NativeV4,
    NordV5,
    Blocked,
}

// Called only with the authenticated, bounded coordinator reply. Keep the
// existing v1-v3 route independent of the native gate. No v4 error or
// disabled v4 assignment may ever enter the legacy Termux adapter.
pub(crate) fn dispatch_route(
    native_enabled: bool, reply: &serde_json::Value,
) -> Result<DispatchRoute, String> {
    match reply.get("state").and_then(|v| v.as_str()) {
        Some("none" | "blocked" | "expired" | "awaiting_arena") if reply.get("job").is_none() =>
            Ok(DispatchRoute::Legacy),
        Some("assigned") => match reply.get("job").and_then(|j| j.get("version")).and_then(|v| v.as_u64()) {
            Some(1..=3) => Ok(DispatchRoute::Legacy),
            Some(4) if !native_enabled => Ok(DispatchRoute::Blocked),
            Some(4) => {
                exact_v4_job(reply, None)?;
                Ok(DispatchRoute::NativeV4)
            },
            // A v5 job never enters the legacy or llama.cpp paths.
            Some(5) if !native_enabled || !NORD_DISPATCH_ENABLED => Ok(DispatchRoute::Blocked),
            Some(5) => {
                exact_v5_nord_job(reply, None)?;
                Ok(DispatchRoute::NordV5)
            },
            _ => Err("Niezgodna wersja przydziału".into()),
        },
        _ => Err("Nieprawidłowy stan przydziału".into()),
    }
}

pub(crate) fn require_quiescence(observed: Result<bool, String>) -> Result<(), String> {
    match observed {
        Ok(true) => Ok(()),
        _ => Err("Niepotwierdzony cleanup silnika natywnego".into()),
    }
}

// Proof minted only after the actual owner thread has joined successfully.
// The result is deliberately separate so STOP may supersede a failed move.
pub(crate) struct JoinedOwner { _private: () }

enum Supervised<T> {
    Finished(T, JoinedOwner),
    StopRecorded,
}

enum Completion {
    Move,
    Stop(String),
}

pub(crate) fn stop_for_lease(
    instruction: StopInstruction, job_id: &str, lease_digest: &str,
) -> Result<Option<String>, String> {
    match instruction {
        StopInstruction::None => Ok(None),
        StopInstruction::NativeStopCheckpoint { job_id: job, request_id, lease_token_sha256 }
            if job == job_id && lease_token_sha256 == lease_digest =>
        {
            Ok(Some(request_id))
        }
        _ => Err("Arena wstrzymała wykonanie bez zgodnego polecenia STOP v4".into()),
    }
}

// A supervisor failure or panic must never detach a live model thread. This
// guard is dropped before the local operation permit or the C++ bridge.
struct EngineThread<'a, T, S: Fn() -> Result<(), String>> {
    owner: Option<JoinHandle<T>>,
    signal: &'a S,
    observations: &'a crate::android_model_lifecycle::OwnerObservations,
}

impl<T, S: Fn() -> Result<(), String>> Drop for EngineThread<'_, T, S> {
    fn drop(&mut self) {
        if let Some(owner) = self.owner.take() {
            let started = Instant::now();
            let _ = (self.signal)();
            let _ = owner.join();
            self.observations.interrupted_and_joined(started);
        }
    }
}

// Same panic-safe ownership guard as inference; resource operations never ACK STOP.
pub(crate) fn join_resource_owner<T>(owner: JoinHandle<T>,
    observations: &crate::android_model_lifecycle::OwnerObservations,
    signal: &impl Fn() -> Result<(), String>, mut check: impl FnMut() -> Result<(), String>,
) -> Result<T, String> {
    let mut engine = EngineThread { owner: Some(owner), signal, observations };
    while !engine.owner.as_ref().is_some_and(JoinHandle::is_finished) {
        check()?;
        thread::sleep(Duration::from_millis(50));
    }
    let joined = engine.owner.take().expect("resource owner").join();
    observations.joined(joined.is_ok());
    joined.map_err(|_| "Resource owner panicked".into())
}

fn supervise<T>(
    owner: JoinHandle<T>,
    observations: &crate::android_model_lifecycle::OwnerObservations,
    signal: &impl Fn() -> Result<(), String>,
    cancelled: &AtomicBool,
    deadline: Instant,
    mut poll: impl FnMut() -> Result<StopInstruction, String>,
    job_id: &str,
    lease_token: &str,
    on_stop: impl FnOnce(JoinHandle<T>, Result<(), String>, String, Instant) -> Result<String, String>,
) -> Result<Supervised<T>, String> {
    let mut engine = EngineThread { owner: Some(owner), signal, observations };
    let digest = crate::hexfmt::hex(Sha256::digest(lease_token.as_bytes()));
    let completion = loop {
        if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
            observations.mark_outcome(crate::android_model_lifecycle::OwnerOutcome::Cancelled);
            return Err("Przerwano lokalne wykonanie lub upłynął jego czas".into());
        }
        // Snapshot BEFORE polling so generation finishing during a poll
        // cannot bypass a STOP observation. The finished path then joins
        // the owner and polls again before result admission.
        let finished = engine.owner.as_ref().is_some_and(JoinHandle::is_finished);
        if let Some(id) = stop_for_lease(poll()?, job_id, &digest)? {
            break Completion::Stop(id);
        }
        if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
            observations.mark_outcome(crate::android_model_lifecycle::OwnerOutcome::Cancelled);
            return Err("Przerwano lokalne wykonanie lub upłynął jego czas".into());
        }
        if finished {
            break Completion::Move;
        }
        thread::sleep(Duration::from_secs(1).min(deadline.saturating_duration_since(Instant::now())));
    };
    match completion {
        Completion::Move => {
            let owner = engine.owner.take().expect("supervisor owns the engine");
            let joined = owner.join();
            observations.joined(joined.is_ok());
            joined.map(|value| Supervised::Finished(value, JoinedOwner { _private: () }))
                .map_err(|_| "Błąd wątku llama.cpp".into())
        }
        Completion::Stop(id) => {
            let started = Instant::now();
            let sent = signal();
            let owner = engine.owner.take().expect("supervisor owns the engine");
            on_stop(owner, sent, id, started).map(|_| Supervised::StopRecorded)
        }
    }
}

// An assignment can become blocked after a clear pause poll. Recheck
// the authenticated pause once before treating the assignment failure as
// final, so a STOP arriving in that interval is not discarded.
pub(crate) async fn pause_with_assignment_check<P, PF, V, VF>(
    mut poll: P, validate: V,
) -> Result<StopInstruction, String>
where
    P: FnMut() -> PF,
    PF: std::future::Future<Output = Result<StopInstruction, String>>,
    V: FnOnce() -> VF,
    VF: std::future::Future<Output = Result<(), String>>,
{
    let instruction = poll().await?;
    if !matches!(instruction, StopInstruction::None) {
        return Ok(instruction);
    }
    if let Err(error) = validate().await {
        let late = poll().await?;
        return if matches!(late, StopInstruction::None) { Err(error) } else { Ok(late) };
    }
    Ok(StopInstruction::None)
}

// A coordinator STOP observed after the owner has joined supersedes the
// unsubmitted move. No matching STOP means result admission may continue,
// but only after explicit native quiescence. Unknown or conflicting state
// is an error, never a successful STOP or result.
fn post_join_stop(
    _joined: &JoinedOwner,
    instruction: StopInstruction,
    job_id: &str,
    lease_token: &str,
    quiescence: impl FnOnce() -> Result<(), String>,
    persist: impl FnOnce(&str) -> Result<(), String>,
) -> Result<bool, String> {
    let digest = crate::hexfmt::hex(Sha256::digest(lease_token.as_bytes()));
    let request = stop_for_lease(instruction, job_id, &digest)?;
    quiescence()?;
    match request {
        Some(id) => { persist(&id)?; Ok(true) }
        None => Ok(false),
    }
}

/// Compare the complete assignment, not only its job ID or model digest.
fn exact_v4_job(reply: &serde_json::Value, expected: Option<&serde_json::Value>)
    -> Result<serde_json::Value, String> {
    let job = reply.get("job").filter(|_| reply.get("state").and_then(|v| v.as_str()) == Some("assigned"))
        .filter(|j| j.get("version").and_then(|v| v.as_u64()) == Some(4))
        .filter(|j| j.get("lease_token").and_then(|v| v.as_str())
            .is_some_and(crate::android_model_cache::valid_digest))
        .ok_or("Brak aktywnego przydziału v4")?;
    if expected.is_some_and(|previous| previous != job) {
        return Err("Przydział v4 zmienił się".into());
    }
    Ok(job.clone())
}

/// #869: v5 assignment for the packaged nord engine and the pinned pack only.
pub(crate) fn exact_v5_nord_job(reply: &serde_json::Value, expected: Option<&serde_json::Value>)
    -> Result<serde_json::Value, String> {
    let job = reply.get("job").filter(|_| reply.get("state").and_then(|v| v.as_str()) == Some("assigned"))
        .filter(|j| j.get("version").and_then(|v| v.as_u64()) == Some(5))
        .filter(|j| j.get("engine_id").and_then(|v| v.as_str()) == Some("nord"))
        .filter(|j| j.get("model_sha256").and_then(|v| v.as_str())
            == Some(crate::android_nord_engine::pack_manifest_sha256().as_str()))
        .filter(|j| j.get("lease_token").and_then(|v| v.as_str())
            .is_some_and(crate::android_model_cache::valid_digest))
        .ok_or("Brak aktywnego przydziału v5 dla silnika nord")?;
    if expected.is_some_and(|previous| previous != job) {
        return Err("Przydział v5 zmienił się".into());
    }
    Ok(job.clone())
}

fn same_admission(a: &crate::android_model_source::ApprovedGguf,
                  b: &crate::android_model_source::ApprovedGguf) -> Result<(), String> {
    if a.model_id != b.model_id || a.version_id != b.version_id || a.decision_id != b.decision_id
        || a.sha256 != b.sha256 || a.size_bytes != b.size_bytes || a.source_url != b.source_url {
        return Err("Admission GGUF zmieniło się".into());
    }
    Ok(())
}

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use crate::android_llama_runtime::{load_verified_embedded_model, EngineControl};
    use crate::android_model_source::{bind_approved_model_to_job, ApprovedGguf};
    use crate::android_native_stop_outbox::StopOutbox;
    use std::sync::Arc;

    #[derive(serde::Deserialize)]
    struct Job {
        version: u64,
        job_id: String,
        lease_token: String,
        model_sha256: String,
        fen: String,
        legal_moves: Vec<String>,
        max_tokens: u64,
        timeout_seconds: u64,
    }

    pub(crate) enum Outcome {
        AwaitingSupervisor,
        MoveReceived(&'static str),
        StopReportDelivered,
    }

    struct CancelWaiter(Arc<AtomicBool>);
    impl Drop for CancelWaiter {
        fn drop(&mut self) {
            self.0.store(true, Ordering::Release);
        }
    }

    async fn transfer_to_supervisor(
        base: String, worker_id: String, token: String,
        permit: crate::android_local_llama::LocalGenerationPermit,
        credential: tokio::sync::RwLockReadGuard<'static, ()>,
        assignment: serde_json::Value, model: ApprovedGguf, job: Job,
        retry: Option<crate::android_supervisor_handoff::Handoff>,
    ) -> Result<Outcome, String> {
        use crate::android_update_coordinator as coordinator;
        use crate::android_supervisor_handoff::Handoff;
        let handoff = Handoff::new(&base, &worker_id, &job.job_id, &job.lease_token, &assignment, &model)?;
        if retry.as_ref().is_some_and(|previous| *previous != handoff) {
            return Err("Przydział lub admission GGUF zmieniło się od przekazania".into());
        }
        crate::android_supervisor_bridge::check_peer()?;
        let cancelled = Arc::new(AtomicBool::new(false));
        let _waiter = CancelWaiter(Arc::clone(&cancelled));
        let runtime = tokio::runtime::Handle::current();
        tauri::async_runtime::spawn_blocking(move || {
            // Local and credential permits are retained through verification and IPC.
            let _credential = credential;
            let mut gate = crate::android_resource_gate::platform::Gate::new()?;
            gate.plan_model(model.size_bytes)?;
            gate.verify(crate::android_resource_gate::Operation::Inference, true)?;
            // Isolated supervisor has no applied-resource contract yet.
            // Keep the existing handoff flag OFF; no policy bypass via recovery.
            let deadline = Instant::now() + Duration::from_secs(job.timeout_seconds);
            let interrupted = || cancelled.load(Ordering::Acquire) || Instant::now() >= deadline;
            let root = crate::android_model_quic::android_gguf_cache_root()?;
            let session = if retry.is_some() {
                crate::android_model_runtime_guard::reopen_supervised_session(
                    &root, &model.sha256, model.size_bytes, &handoff, &permit, interrupted,
                )?
            } else {
                crate::android_model_runtime_guard::open_verified_session_cancellable(
                    &root, &model.sha256, model.size_bytes, interrupted,
                )?
            };
            let current = runtime.block_on(async {
                tokio::time::timeout_at(deadline.into(), coordinator::fetch_my_approved_gguf(
                    &base, &worker_id, &token, &assignment,
                )).await.map_err(|_| "Admission timeout".to_owned())?
            })?;
            same_admission(&model, &current)?;
            if interrupted() { return Err("Przekazanie anulowane".into()); }
            if retry.is_none() {
                crate::android_supervisor_handoff::persist(&handoff)?;
            }
            runtime.block_on(async {
                tokio::time::timeout_at(deadline.into(), coordinator::offer_supervisor_handoff(
                    &base, &worker_id, &token, &job.job_id, &job.lease_token,
                )).await.map_err(|_| "Brak potwierdzenia przekazania".to_owned())?
            })?;
            if interrupted() { return Err("Przekazanie wymaga uzgodnienia".into()); }
            gate.storage(0)?;
            gate.verify(crate::android_resource_gate::Operation::Inference, true)?;
            crate::android_supervisor_bridge::transfer(&handoff, &current, &session)?;
            // The remote FD is now owned by the independent companion. The
            // persistent local fence survives dropping these process-local guards.
            drop(session);
            drop(permit);
            Ok(Outcome::AwaitingSupervisor)
        }).await.map_err(|_| "Nie można przekazać zweryfikowanego GGUF".to_owned())?
    }

    /// Retry the first delivery only if Arena found no registered instance.
    /// Full original workload/admission fingerprints and fresh auth are required;
    /// the companion's owner guard and Arena's registration CAS arbitrate races.
    pub(crate) async fn retry_unregistered_handoff(
        base: String, worker_id: String, token: String,
        permit: crate::android_local_llama::LocalGenerationPermit,
        credential: tokio::sync::RwLockReadGuard<'static, ()>,
        handoff: crate::android_supervisor_handoff::Handoff,
    ) -> Result<Outcome, String> {
        use crate::android_update_coordinator as coordinator;
        if !NATIVE_DISPATCH_ENABLED || !SUPERVISOR_HANDOFF_ENABLED {
            return Ok(Outcome::AwaitingSupervisor);
        }
        handoff.verify_binding(&base, &worker_id)?;
        if crate::android_update_recovery::load_pending()?.is_some()
            || crate::android_update_install_journal::load()?.is_some()
            || StopOutbox.load().map_err(|_| "Dziennik STOP niedostępny")?.is_some() {
            return Err("Nierozliczone dzienniki blokują przekazanie".into());
        }
        let reply = coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?;
        if reply.get("state").and_then(|v| v.as_str()) != Some("assigned") {
            // No descriptor or new inference in this path. An already offered
            // but unregistered STOP may be claimed by an empty isolated Binder.
            let _ = tauri::async_runtime::spawn_blocking(move ||
                crate::android_supervisor_bridge::recover(&handoff)
            ).await.map_err(|_| "Nie można odzyskać sesji nadzorcy")??;
            return Ok(Outcome::AwaitingSupervisor);
        }
        let assignment = exact_v4_job(&reply, None)?;
        let job: Job = serde_json::from_value(assignment.clone()).map_err(|_| "Nieprawidłowy przydział v4")?;
        if job.job_id != handoff.job_id() || crate::hexfmt::hex(Sha256::digest(job.lease_token.as_bytes())) != handoff.lease_sha256()
            || !(1..=600).contains(&job.timeout_seconds) || !(1..=1024).contains(&job.max_tokens) {
            return Err("Przydział nie odpowiada dziennikowi przekazania".into());
        }
        let model = coordinator::fetch_my_approved_gguf(&base, &worker_id, &token, &assignment).await?;
        bind_approved_model_to_job(&job.model_sha256, &model)?;
        transfer_to_supervisor(base, worker_id, token, permit, credential, assignment, model, job, Some(handoff)).await
    }

    /// Native-only entry, reached through authenticated dispatch while retaining
    /// both permits. Never accept IPC job/model/token or release and reacquire
    /// the generation permit between routing and execution.
    /// Receipt is not checkpoint application. The native route remains OFF.
    pub(crate) async fn run(
        base: String, worker_id: String,
        mut permit: crate::android_local_llama::LocalGenerationPermit,
        credential: tokio::sync::RwLockReadGuard<'static, ()>,
        reply: serde_json::Value,
    ) -> Result<Outcome, String> {
        use crate::android_update_coordinator as coordinator;
        if !NATIVE_DISPATCH_ENABLED { return Err("Dispatch v4 wyłączony".into()); }
        // Re-read the exact CredentialVault binding with the original
        // credential permit still held. It remains held through join/delivery.
        let token = crate::token_entry()?.get_password(&base, &worker_id)?;
        if StopOutbox.drain_pending(&permit, &base, &worker_id, &token).await? {
            return Ok(Outcome::StopReportDelivered);
        }
        if crate::android_update_recovery::load_pending()?.is_some()
            || crate::android_update_install_journal::load()?.is_some() {
            return Err("Aktualizacja APK blokuje inferencję v4".into());
        }
        let expected = exact_v4_job(&reply, None)?;
        let assignment = exact_v4_job(
            &coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?, Some(&expected))?;
        let model = coordinator::fetch_my_approved_gguf(&base, &worker_id, &token, &assignment).await?;
        let job: Job = serde_json::from_value(assignment.clone())
            .map_err(|_| "Nieprawidłowy przydział wykonawcy v4")?;
        if job.version != 4 || !crate::android_model_cache::valid_digest(&job.lease_token)
            || !(1..=600).contains(&job.timeout_seconds) || !(1..=1024).contains(&job.max_tokens)
        {
            return Err("Nieprawidłowa dzierżawa lub limity v4".into());
        }
        bind_approved_model_to_job(&job.model_sha256, &model)?;
        if StopOutbox.load().map_err(|_| "Dziennik STOP niedostępny")?.is_some()
            || crate::android_update_recovery::load_pending()?.is_some()
            || crate::android_update_install_journal::load()?.is_some()
        {
            return Err("Worker wymaga uzgodnienia przed rozpoczęciem inferencji".into());
        }

        if SUPERVISOR_HANDOFF_ENABLED {
            return transfer_to_supervisor(base, worker_id, token, permit, credential, assignment, model, job, None).await;
        }

        let cancelled = Arc::new(AtomicBool::new(false));
        let _waiter = CancelWaiter(Arc::clone(&cancelled));
        let runtime = tokio::runtime::Handle::current();
        tauri::async_runtime::spawn_blocking(move || {
            let _credential = credential;
            let deadline = Instant::now() + Duration::from_secs(job.timeout_seconds);
            let read_pause_once = || {
                let poll_deadline = deadline.min(Instant::now() + Duration::from_secs(5));
                runtime.block_on(async {
                    tokio::time::timeout_at(poll_deadline.into(), pause_with_assignment_check(
                        || coordinator::poll_pause_instruction(&base, &worker_id, &token),
                        || async {
                            exact_v4_job(&coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?, Some(&assignment))?;
                            Ok(())
                        },
                    )).await
                        .map_err(|_| "Przekroczono czas odczytu polecenia STOP".to_owned())?
                })
            };
            // #1039: a lost connection does not throw the move away.
            let read_pause = || crate::arena_link::patient(
                deadline, &cancelled, Duration::from_secs(2), &read_pause_once);
            if !matches!(read_pause()?, StopInstruction::None) || cancelled.load(Ordering::Acquire)
                || Instant::now() >= deadline
            {
                return Err("Arena lub aplikacja wstrzymała uruchomienie modelu".into());
            }
            let control = EngineControl::begin(&permit)?;
            let stop_latched = Arc::new(AtomicBool::new(false));
            let signal = || {
                stop_latched.store(true, Ordering::Release);
                control.stop()
            };
            let engine_base = base.clone();
            let engine_worker = worker_id.clone();
            let engine_token = token.clone();
            let engine_assignment = assignment.clone();
            let engine_model = model.clone();
            let model_after = model.clone();
            let engine_runtime = runtime.clone();
            let engine_cancel = cancelled.clone();
            let engine_stop = stop_latched.clone();
            let observations = crate::android_model_lifecycle::OwnerObservations::default();
            let measurement_session = crate::android_model_lifecycle::MeasurementSession::new(&model).ok();
            let mut observation_scope = crate::android_runtime_observation::LocalOwnerObservationScope::new(
                measurement_session.as_ref(), observations.clone());
            let owner_observations = observations.clone();
            let owner = thread::Builder::new().name("arena-llama".into())
                .spawn(move || -> Result<(String, crate::android_model_lifecycle::MeasurementSample), String> {
                    let interrupted = || {
                        let requested = engine_cancel.load(Ordering::Acquire)
                            || engine_stop.load(Ordering::Acquire) || Instant::now() >= deadline;
                        if requested {
                            owner_observations.mark_outcome(crate::android_model_lifecycle::OwnerOutcome::Cancelled);
                        }
                        requested
                    };
                    if interrupted() { return Err("Wykonanie anulowane".into()); }
                    let mut gate = crate::android_resource_gate::platform::Gate::new()?;
                    gate.plan_model(model.size_bytes)?;
                    gate.verify(crate::android_resource_gate::Operation::Inference, true)?;
                    let load_started = Instant::now();
                    let engine = load_verified_embedded_model(&model.sha256, model.size_bytes, &interrupted, &mut gate)?;
                    owner_observations.loaded(load_started);
                    let engine = crate::android_model_lifecycle::ObservedOwner::new(engine, owner_observations.clone());
                    let current = engine_runtime.block_on(async {
                        tokio::time::timeout_at(deadline.into(), coordinator::fetch_my_approved_gguf(
                            &engine_base, &engine_worker, &engine_token, &engine_assignment,
                        )).await.map_err(|_| "Admission timeout".to_owned())?
                    })?;
                    if let Err(error) = same_admission(&engine_model, &current) {
                        owner_observations.mark_outcome(crate::android_model_lifecycle::OwnerOutcome::Refused);
                        return Err(error);
                    }
                    if interrupted() { return Err("Wykonanie anulowane".into()); }
                    let session = match measurement_session {
                        Some(session) => session,
                        None => crate::android_model_lifecycle::MeasurementSession::new(&current)?,
                    };
                    gate.storage(0)?;
                    gate.verify(crate::android_resource_gate::Operation::Inference, true)?;
                    let (uci, metrics) = match engine.propose_uci(&job.fen, &job.legal_moves, job.max_tokens) {
                        Ok(value) => value,
                        Err(error) => {
                            let _ = interrupted(); // record a known cancellation request, if any
                            return Err(error);
                        }
                    };
                    let native = engine.observe_runtime();
                    let resources = crate::android_resource_snapshot::sample(true, true).ok().flatten();
                    drop(engine);
                    let mut sample = session.sample("inference", job.max_tokens.min(16), metrics)?;
                    sample.observe_owner(owner_observations.snapshot(), resources);
                    sample.observe_native(native);
                    Ok((uci, sample))
                }).map_err(|_| "Nie można uruchomić wątku llama.cpp")?;
            let result = supervise(
                owner, &observations, &signal, &cancelled, deadline, &read_pause,
                &job.job_id, &job.lease_token,
                |engine, sent, request, started| StopOutbox::persist_after_join(
                    &mut permit, &control, engine, sent, Ok(request), started, &observations, &base, &worker_id,
                    &job.job_id, &job.lease_token,
                ),
            )?;
            match result {
                Supervised::Finished(move_result, joined) => {
                    // A local observation is not acceptance of the move.
                    observation_scope.complete(move_result.as_ref().ok().map(|(_, sample)| sample));
                    // Both polls are after join. A STOP arriving during
                    // admission revalidation takes priority even when that
                    // revalidation fails. Never send the discarded move.
                    let inspect_stop = |permit: &mut crate::android_local_llama::LocalGenerationPermit| {
                        post_join_stop(
                            &joined, read_pause()?, &job.job_id, &job.lease_token,
                            || control.confirm_quiescence(),
                            |request| StopOutbox::persist_after_finished(
                                permit, &joined, &control, &base, &worker_id,
                                &job.job_id, request, &job.lease_token,
                            ),
                        )
                    };
                    let deliver_stop = |permit: &crate::android_local_llama::LocalGenerationPermit| {
                        if runtime.block_on(StopOutbox.drain_pending(permit, &base, &worker_id, &token))? {
                            Ok(Outcome::StopReportDelivered)
                        } else {
                            Err("Missing persisted STOP".into())
                        }
                    };
                    if inspect_stop(&mut permit)? {
                        return deliver_stop(&permit);
                    }
                    let (uci, _measurements) = move_result?;
                    let admission = runtime.block_on(async {
                        tokio::time::timeout_at(deadline.into(), coordinator::fetch_my_approved_gguf(
                            &base, &worker_id, &token, &assignment,
                        )).await.map_err(|_| "Admission timeout".to_owned())?
                    });
                    if inspect_stop(&mut permit)? {
                        return deliver_stop(&permit);
                    }
                    same_admission(&model_after, &admission?)?;
                    control.confirm_quiescence()?;
                    if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
                        return Err("Wykonanie anulowane".into());
                    }
                    let received = runtime.block_on(async {
                        tokio::time::timeout_at(deadline.into(), coordinator::submit_bound_inference_move(
                            &base, &worker_id, &token, &job.job_id, &uci, Some(&job.lease_token),
                        )).await.map_err(|_| "Result delivery uncertain".to_owned())?
                    });
                    match received {
                        Ok(receipt) => Ok(Outcome::MoveReceived(receipt)),
                        Err(error) => {
                            // A racing STOP may fence the submission. Never
                            // retry an uncertain move; only a newly observed,
                            // exact STOP can enter the existing outbox.
                            if Instant::now() < deadline && inspect_stop(&mut permit)? {
                                return deliver_stop(&permit);
                            }
                            Err(error)
                        }
                    }
                },
                Supervised::StopRecorded => {
                    // Persisted before delivery; only verified receipt can delete.
                    if runtime.block_on(StopOutbox.drain_pending(&permit, &base, &worker_id, &token))? {
                        Ok(Outcome::StopReportDelivered)
                    } else {
                        Err("Missing persisted STOP".into())
                    }
                },
            }
        }).await.map_err(|_| "Błąd nadzorcy natywnego silnika".to_owned())?
    }
}

#[cfg(target_os = "android")]
pub(crate) use android::{run, Outcome, retry_unregistered_handoff};

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::sync::mpsc;

    fn instruction(lease: &str) -> StopInstruction {
        StopInstruction::NativeStopCheckpoint {
            job_id: "game_12345678".into(),
            request_id: "b".repeat(32),
            lease_token_sha256: crate::hexfmt::hex(Sha256::digest(lease.as_bytes())),
        }
    }

    fn joined_owner() -> JoinedOwner {
        match supervise(
            thread::spawn(|| "move"),
            &crate::android_model_lifecycle::OwnerObservations::default(),
            &|| Ok(()),
            &AtomicBool::new(false),
            Instant::now() + Duration::from_secs(3),
            || Ok(StopInstruction::None),
            "game_12345678", &"a".repeat(64),
            |_, _, _, _| panic!("unexpected STOP"),
        ).unwrap() {
            Supervised::Finished(_, joined) => joined,
            Supervised::StopRecorded => panic!("unexpected STOP"),
        }
    }

    #[test]
    fn stop_arriving_between_pause_poll_and_assignment_check_is_reobserved() {
        let lease = "a".repeat(64);
        let mut polls = std::collections::VecDeque::from([
            StopInstruction::None, instruction(&lease),
        ]);
        let stop = tauri::async_runtime::block_on(pause_with_assignment_check(
            || std::future::ready(Ok(polls.pop_front().unwrap())),
            || std::future::ready(Err("assignment fenced".into())),
        )).unwrap();
        let digest = crate::hexfmt::hex(Sha256::digest(lease.as_bytes()));
        assert_eq!(stop_for_lease(stop, "game_12345678", &digest).unwrap(), Some("b".repeat(32)));
        assert!(polls.is_empty());

        let mut polls = std::collections::VecDeque::from([StopInstruction::None, StopInstruction::None]);
        let result = tauri::async_runtime::block_on(pause_with_assignment_check(
            || std::future::ready(Ok(polls.pop_front().unwrap())),
            || std::future::ready(Err("stale assignment".into())),
        ));
        assert_eq!(result.err().as_deref(), Some("stale assignment"));
        assert!(polls.is_empty());
    }

    #[test]
    fn late_stop_after_join_wins_over_result_and_persists_exact_request() {
        let joined = joined_owner();
        let lease = "a".repeat(64);
        let checked = std::cell::Cell::new(false);
        let persisted = std::cell::Cell::new(false);
        // Initial post-join observation is clear. STOP arrives on the
        // subsequent observation, e.g. while refreshing model admission.
        assert!(!post_join_stop(
            &joined, StopInstruction::None, "game_12345678", &lease,
            || Ok(()), |_| panic!("no STOP to persist"),
        ).unwrap());
        assert!(post_join_stop(
            &joined, instruction(&lease), "game_12345678", &lease,
            || { checked.set(true); Ok(()) },
            |request| {
                assert!(checked.get());
                assert_eq!(request, "b".repeat(32));
                persisted.set(true);
                Ok(())
            },
        ).unwrap());
        assert!(persisted.get());
    }

    #[test]
    fn late_stop_persists_even_with_diagnostic_registry_held() {
        let joined = joined_owner();
        let lease = "a".repeat(64);
        crate::android_runtime_observation::with_busy_finalization_for_test(|| {
            assert!(post_join_stop(&joined, instruction(&lease), "game_12345678", &lease,
                || Ok(()), |request| { assert_eq!(request, "b".repeat(32)); Ok(()) }).unwrap());
        });
    }

    #[test]
    fn post_join_gate_rejects_bad_quiescence_wrong_lease_and_write_failure() {
        let joined = joined_owner();
        let lease = "a".repeat(64);
        for stop in [StopInstruction::None, instruction(&lease)] {
            assert!(post_join_stop(
                &joined, stop, "game_12345678", &lease,
                || require_quiescence(Ok(false)),
                |_| panic!("unconfirmed cleanup must not persist"),
            ).is_err());
        }
        assert!(post_join_stop(
            &joined, instruction(&"c".repeat(64)), "game_12345678", &lease,
            || Ok(()), |_| panic!("wrong lease must not persist"),
        ).is_err());
        assert!(post_join_stop(
            &joined, instruction(&lease), "other_game", &lease,
            || Ok(()), |_| panic!("wrong job must not persist"),
        ).is_err());
        assert!(post_join_stop(
            &joined, instruction(&lease), "game_12345678", &lease,
            || Ok(()), |_| Err("outbox unavailable".into()),
        ).is_err());
        assert!(post_join_stop(
            &joined, StopInstruction::AwaitReconciliation, "game_12345678", &lease,
            || Ok(()), |_| panic!("unknown STOP must not persist"),
        ).is_err());
    }

    #[test]
    fn dispatch_routes_only_v4_and_preserves_legacy_versions() {
        for version in 1..=3 {
            let reply = serde_json::json!({"state":"assigned","job":{"version":version}});
            for enabled in [false, true] {
                assert_eq!(dispatch_route(enabled, &reply).unwrap(), DispatchRoute::Legacy);
            }
        }
        let mut reply = serde_json::json!({"state":"assigned","job":{"version":4,"lease_token":"a".repeat(64)}});
        assert_eq!(dispatch_route(false, &reply).unwrap(), DispatchRoute::Blocked);
        assert_eq!(dispatch_route(true, &reply).unwrap(), DispatchRoute::NativeV4);
        reply["job"]["lease_token"] = serde_json::json!("bad");
        assert!(dispatch_route(true, &reply).is_err());
        reply["job"]["version"] = serde_json::json!(5);
        assert!(dispatch_route(true, &reply).is_err());
        // #869: a v5 job is never Legacy; with dispatch off it is only blocked.
        assert_eq!(dispatch_route(false, &reply).unwrap(), DispatchRoute::Blocked);
        reply["job"]["version"] = serde_json::json!(6);
        assert!(dispatch_route(true, &reply).is_err());
        assert!(dispatch_route(false, &reply).is_err());
        for state in ["none", "blocked", "expired", "awaiting_arena"] {
            let reply = serde_json::json!({"state":state});
            for enabled in [false, true] {
                assert_eq!(dispatch_route(enabled, &reply).unwrap(), DispatchRoute::Legacy);
            }
        }
        assert!(dispatch_route(true, &serde_json::json!({"state":"none","job":{}})).is_err());
    }

    #[test]
    fn nord_v5_needs_engine_pack_identity_and_lease() {
        let pack = crate::android_nord_engine::pack_manifest_sha256();
        let good = serde_json::json!({"state":"assigned","job":{"version":5,"engine_id":"nord",
            "model_sha256":pack,"lease_token":"a".repeat(64)}});
        assert_eq!(dispatch_route(true, &good).unwrap(), DispatchRoute::NordV5);
        assert_eq!(exact_v5_nord_job(&good, None).unwrap(), good["job"]);
        for (field, value) in [("engine_id", serde_json::json!("llama.cpp")),
                               ("model_sha256", serde_json::json!("b".repeat(64))),
                               ("lease_token", serde_json::json!("short")),
                               ("version", serde_json::json!(4))] {
            let mut bad = good.clone();
            bad["job"][field] = value;
            assert!(exact_v5_nord_job(&bad, None).is_err(), "{field}");
        }
        let mut changed = good["job"].clone();
        changed["fen"] = serde_json::json!("x");
        assert!(exact_v5_nord_job(&good, Some(&changed)).is_err());
    }

    #[test]
    fn dispatch_is_on_handoff_off_and_quiescence_fails_closed() {
        // #295 practical path (owner decision 21.12.2026): in-process native
        // dispatch ON, isolated supervisor handoff stays OFF.
        assert!(NATIVE_DISPATCH_ENABLED);
        assert!(!SUPERVISOR_HANDOFF_ENABLED);
        assert!(require_quiescence(Ok(true)).is_ok());
        assert!(require_quiescence(Ok(false)).is_err());
        assert!(require_quiescence(Err("bridge unavailable".into())).is_err());
    }

    #[test]
    fn result_payload_keeps_fencing_and_legacy_distinct() {
        use crate::android_update_coordinator::inference_result_payload;
        let lease = "a".repeat(64);
        let v4 = inference_result_payload("game_12345678", "e2e4", Some(&lease)).unwrap();
        assert_eq!(v4, serde_json::json!({"version":2,"job_id":"game_12345678","uci":"e2e4","lease_token":lease}));
        let legacy = inference_result_payload("game_12345678", "e2e4", None).unwrap();
        assert_eq!(legacy, serde_json::json!({"version":1,"job_id":"game_12345678","uci":"e2e4"}));
        assert!(inference_result_payload("game_12345678", "e2e4", Some("bad")).is_err());
    }

    #[test]
    fn exact_v4_assignment_rejects_replaced_lease_and_nonactive_jobs() {
        let job = serde_json::json!({"version":4,"job_id":"game_12345678","lease_token":"a".repeat(64),"model_sha256":"b".repeat(64)});
        let mut reply = serde_json::json!({"state":"assigned","job":job});
        assert_eq!(exact_v4_job(&reply, Some(&job)).unwrap(), job);
        reply["job"]["lease_token"] = serde_json::json!("c".repeat(64));
        assert!(exact_v4_job(&reply, Some(&job)).is_err());
        reply["job"]["version"] = serde_json::json!(3);
        assert!(exact_v4_job(&reply, None).is_err());
        reply["job"] = job.clone();
        reply["state"] = serde_json::json!("expired");
        assert!(exact_v4_job(&reply, None).is_err());
    }

    #[test]
    fn admission_revalidation_covers_identity_digest_size_and_source() {
        use crate::android_model_source::ApprovedGguf;
        let model = ApprovedGguf {model_id:1,version_id:2,decision_id:3,sha256:"a".repeat(64),size_bytes:42,source_url:"pinned".into()};
        assert!(same_admission(&model,&model).is_ok());
        let mut changed = model.clone(); changed.size_bytes += 1;
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.source_url.push('x');
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.sha256 = "b".repeat(64);
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.model_id += 1;
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.version_id += 1;
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.decision_id += 1;
        assert!(same_admission(&model,&changed).is_err());
    }

    #[test]
    fn matching_stop_signals_and_joins_before_persisting() {
        use crate::android_native_stop_outbox::complete_joined_stop;

        let lease = "a".repeat(64);
        let (stop, engine) = mpsc::channel();
        let cleaned = std::sync::Arc::new(AtomicBool::new(false));
        let owner_cleaned = cleaned.clone();
        let owner = thread::spawn(move || {
            assert!(engine.recv_timeout(Duration::from_secs(2)).is_ok());
            owner_cleaned.store(true, Ordering::Release);
            "unsubmitted move"
        });
        let outcome = supervise(
            owner, &crate::android_model_lifecycle::OwnerObservations::default(), &|| stop.send(()).map_err(|_| "missing owner".into()),
            &AtomicBool::new(false), Instant::now() + Duration::from_secs(3),
            || Ok(instruction(&lease)), "game_12345678", &lease,
            |engine, sent, request, _started| complete_joined_stop(engine, sent, Ok(request), |id| {
                assert!(cleaned.load(Ordering::Acquire));
                assert_eq!(id, "b".repeat(32));
                Ok(())
            }),
        );
        assert!(matches!(outcome, Ok(Supervised::StopRecorded)));
    }

    #[test]
    fn early_stop_join_is_not_a_substitute_for_quiescence() {
        use crate::android_native_stop_outbox::{complete_joined_stop, persist_only_if_quiesced, OutboxError};
        let cleaned = std::sync::Arc::new(AtomicBool::new(false));
        let owner_cleaned = cleaned.clone();
        let owner = thread::spawn(move || {
            owner_cleaned.store(true, Ordering::Release);
        });
        let result = complete_joined_stop(owner, Ok(()), Ok("b".repeat(32)), |_| {
            persist_only_if_quiesced(
                || {
                    assert!(cleaned.load(Ordering::Acquire));
                    require_quiescence(Ok(false))
                },
                || panic!("join without native quiescence must not write STOP"),
            ).map_err(|_| OutboxError::Storage)
        });
        assert!(result.is_err());
    }

    #[test]
    fn mismatched_lease_and_waiter_cancellation_join_without_recording_stop() {
        for cancelled in [false, true] {
            let (stop, engine) = mpsc::channel();
            let (done, finished) = mpsc::channel();
            let owner = thread::spawn(move || {
                engine.recv_timeout(Duration::from_secs(2)).unwrap();
                done.send(()).unwrap();
            });
            let outcome = supervise(
                owner, &crate::android_model_lifecycle::OwnerObservations::default(), &|| stop.send(()).map_err(|_| "missing owner".into()),
                &AtomicBool::new(cancelled), Instant::now() + Duration::from_secs(3),
                || Ok(instruction(&"c".repeat(64))), "game_12345678", &"a".repeat(64),
                |_, _, _, _| panic!("must not persist an unproven STOP"),
            );
            assert!(outcome.is_err());
            assert!(finished.try_recv().is_ok());
        }
    }

    #[test]
    fn completed_move_is_discarded_on_coordinator_error() {
        let outcome = supervise(
            thread::spawn(|| "unsubmitted move"), &crate::android_model_lifecycle::OwnerObservations::default(), &|| Ok(()),
            &AtomicBool::new(false), Instant::now() + Duration::from_secs(3),
            || Err("coordinator unavailable".into()), "game_12345678", &"a".repeat(64),
            |_, _, _, _| panic!("must not persist an unproven STOP"),
        );
        assert!(outcome.is_err());
    }
}

#[cfg(test)]
#[test]
fn resource_owner_is_stopped_and_joined_on_denial_or_panic() {
    use std::sync::Arc;
    for panic in [false, true] {
        let stop = Arc::new(AtomicBool::new(false));
        let done = Arc::new(AtomicBool::new(false));
        let (s, d) = (stop.clone(), done.clone());
        let owner = thread::spawn(move || {
            while !s.load(Ordering::Acquire) { thread::yield_now(); }
            d.store(true, Ordering::Release);
        });
        let signal = || { stop.store(true, Ordering::Release); Ok(()) };
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| join_resource_owner(owner, &crate::android_model_lifecycle::OwnerObservations::default(), &signal, || {
            if panic { panic!("synthetic supervisor panic"); }
            Err("denied".into())
        })));
        assert!(done.load(Ordering::Acquire));
        if panic { assert!(result.is_err()); } else { assert!(result.unwrap().is_err()); }
    }
}

#[cfg(test)]
#[test]
fn cancel_observation_is_recorded_only_after_owner_cleanup_and_join() {
    use crate::android_model_lifecycle::{OwnerObservations, ObservedOwner};
    use std::sync::mpsc;
    let observations = OwnerObservations::default();
    let owner_observations = observations.clone();
    let (tx, rx) = mpsc::channel();
    let owner = thread::spawn(move || {
        owner_observations.loaded(Instant::now());
        let _owned = ObservedOwner::new((), owner_observations.clone());
        rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert!(owner_observations.snapshot().cancel_to_join_ns.is_none());
    });
    let signal = || {
        assert!(observations.snapshot().cancel_to_join_ns.is_none());
        tx.send(()).map_err(|_| "missing owner".into())
    };
    assert!(join_resource_owner(owner, &observations, &signal, || Err("denied".into())).is_err());
    let result = observations.snapshot();
    assert!(result.load_ns.is_some());
    assert!(result.cleanup_ns.is_some());
    assert!(result.cancel_to_join_ns.is_some());
}
