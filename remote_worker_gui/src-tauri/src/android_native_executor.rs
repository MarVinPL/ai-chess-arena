//! Private v4 execution lifecycle. The dispatch admission and result submission
//! gates belong to the coordinator. Nothing here registers an IPC command.
use crate::android_update_coordinator::StopInstruction;
use sha2::{Digest, Sha256};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

enum Supervised<T> {
    Finished(T),
    StopRecorded,
}

enum Completion {
    Move,
    Stop(String),
}

fn stop_for_lease(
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
}

impl<T, S: Fn() -> Result<(), String>> Drop for EngineThread<'_, T, S> {
    fn drop(&mut self) {
        if let Some(owner) = self.owner.take() {
            let _ = (self.signal)();
            let _ = owner.join();
        }
    }
}

fn supervise<T>(
    owner: JoinHandle<T>,
    signal: &impl Fn() -> Result<(), String>,
    cancelled: &AtomicBool,
    deadline: Instant,
    mut poll: impl FnMut() -> Result<StopInstruction, String>,
    job_id: &str,
    lease_token: &str,
    on_stop: impl FnOnce(JoinHandle<T>, Result<(), String>, String) -> Result<String, String>,
) -> Result<Supervised<T>, String> {
    let mut engine = EngineThread { owner: Some(owner), signal };
    let digest = format!("{:x}", Sha256::digest(lease_token.as_bytes()));
    let completion = loop {
        if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
            return Err("Przerwano lokalne wykonanie lub upłynął jego czas".into());
        }
        // Snapshot BEFORE polling so a normal result always has a post-join
        // STOP observation, even if generation finishes during an HTTP poll.
        let finished = engine.owner.as_ref().is_some_and(JoinHandle::is_finished);
        if let Some(id) = stop_for_lease(poll()?, job_id, &digest)? {
            break Completion::Stop(id);
        }
        if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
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
            owner.join().map(Supervised::Finished).map_err(|_| "Błąd wątku llama.cpp".into())
        }
        Completion::Stop(id) => {
            let sent = signal();
            let owner = engine.owner.take().expect("supervisor owns the engine");
            on_stop(owner, sent, id).map(|_| Supervised::StopRecorded)
        }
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

fn same_admission(a: &crate::android_model_source::ApprovedGguf,
                  b: &crate::android_model_source::ApprovedGguf) -> Result<(), String> {
    if a.sha256 != b.sha256 || a.size_bytes != b.size_bytes || a.source_url != b.source_url {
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
        MoveReceived(&'static str),
        StopReportDelivered,
    }

    struct CancelWaiter(Arc<AtomicBool>);
    impl Drop for CancelWaiter {
        fn drop(&mut self) {
            self.0.store(true, Ordering::Release);
        }
    }

    /// Native-only entry: fetch authority directly, never accept IPC job/model/token.
    /// Receipt is not checkpoint application; no dispatch registration.
    pub(crate) async fn run(
        base: String, worker_id: String,
    ) -> Result<Outcome, String> {
        use crate::android_update_coordinator as coordinator;
        let mut permit = crate::android_local_llama::acquire_native_generation()?;
        let credential = crate::credential_use_permit()?;
        let token = crate::token_entry()?.get_password(&base, &worker_id)?;
        if StopOutbox.drain_pending(&permit, &base, &worker_id, &token).await? {
            return Ok(Outcome::StopReportDelivered);
        }
        let assignment = exact_v4_job(
            &coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?, None)?;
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

        let cancelled = Arc::new(AtomicBool::new(false));
        let _waiter = CancelWaiter(Arc::clone(&cancelled));
        let runtime = tokio::runtime::Handle::current();
        tauri::async_runtime::spawn_blocking(move || {
            let _credential = credential;
            let deadline = Instant::now() + Duration::from_secs(job.timeout_seconds);
            let read_pause = || {
                let poll_deadline = deadline.min(Instant::now() + Duration::from_secs(5));
                runtime.block_on(async {
                    tokio::time::timeout_at(poll_deadline.into(), async {
                        let stop = coordinator::poll_pause_instruction(&base, &worker_id, &token).await?;
                        if matches!(stop, StopInstruction::None) {
                            exact_v4_job(&coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?, Some(&assignment))?;
                        }
                        Ok(stop)
                    }).await
                        .map_err(|_| "Przekroczono czas odczytu polecenia STOP".to_owned())?
                })
            };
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
            let owner = thread::Builder::new().name("arena-llama".into())
                .spawn(move || {
                    let interrupted = || engine_cancel.load(Ordering::Acquire)
                        || engine_stop.load(Ordering::Acquire) || Instant::now() >= deadline;
                    if interrupted() { return Err("Wykonanie anulowane".into()); }
                    let engine = load_verified_embedded_model(&model.sha256, model.size_bytes, &interrupted)?;
                    let current = engine_runtime.block_on(async {
                        tokio::time::timeout_at(deadline.into(), coordinator::fetch_my_approved_gguf(
                            &engine_base, &engine_worker, &engine_token, &engine_assignment,
                        )).await.map_err(|_| "Admission timeout".to_owned())?
                    })?;
                    same_admission(&engine_model, &current)?;
                    if interrupted() {
                        return Err("Wykonanie anulowane".into());
                    }
                    engine.propose_uci(&job.fen, &job.legal_moves, job.max_tokens)
                }).map_err(|_| "Nie można uruchomić wątku llama.cpp")?;
            let result = supervise(
                owner, &signal, &cancelled, deadline, &read_pause,
                &job.job_id, &job.lease_token,
                |engine, sent, request| StopOutbox::persist_after_join(
                    &mut permit, engine, sent, Ok(request), &base, &worker_id,
                    &job.job_id, &job.lease_token,
                ),
            )?;
            match result {
                Supervised::Finished(move_result) => {
                    let uci = move_result?;
                    let current = runtime.block_on(async {
                        tokio::time::timeout_at(deadline.into(), coordinator::fetch_my_approved_gguf(
                            &base, &worker_id, &token, &assignment,
                        )).await.map_err(|_| "Admission timeout".to_owned())?
                    })?;
                    same_admission(&model_after, &current)?;
                    if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
                        return Err("Wykonanie anulowane".into());
                    }
                    if !matches!(read_pause()?, StopInstruction::None) {
                        return Err("STOP fences result submission".into());
                    }
                    if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
                        return Err("Wykonanie anulowane".into());
                    }
                    let received = runtime.block_on(async {
                        tokio::time::timeout_at(deadline.into(), coordinator::submit_bound_inference_move(
                            &base, &worker_id, &token, &job.job_id, &uci, Some(&job.lease_token),
                        )).await.map_err(|_| "Result delivery uncertain".to_owned())?
                    })?;
                    Ok(Outcome::MoveReceived(received))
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
pub(crate) use android::{run, Outcome};

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::sync::mpsc;

    fn instruction(lease: &str) -> StopInstruction {
        StopInstruction::NativeStopCheckpoint {
            job_id: "game_12345678".into(),
            request_id: "b".repeat(32),
            lease_token_sha256: format!("{:x}", Sha256::digest(lease.as_bytes())),
        }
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
    fn admission_revalidation_covers_digest_size_and_source() {
        use crate::android_model_source::ApprovedGguf;
        let model = ApprovedGguf {sha256:"a".repeat(64),size_bytes:42,source_url:"pinned".into()};
        assert!(same_admission(&model,&model).is_ok());
        let mut changed = model.clone(); changed.size_bytes += 1;
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.source_url.push('x');
        assert!(same_admission(&model,&changed).is_err());
        changed = model.clone(); changed.sha256 = "b".repeat(64);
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
            owner, &|| stop.send(()).map_err(|_| "missing owner".into()),
            &AtomicBool::new(false), Instant::now() + Duration::from_secs(3),
            || Ok(instruction(&lease)), "game_12345678", &lease,
            |engine, sent, request| complete_joined_stop(engine, sent, Ok(request), |id| {
                assert!(cleaned.load(Ordering::Acquire));
                assert_eq!(id, "b".repeat(32));
                Ok(())
            }),
        );
        assert!(matches!(outcome, Ok(Supervised::StopRecorded)));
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
                owner, &|| stop.send(()).map_err(|_| "missing owner".into()),
                &AtomicBool::new(cancelled), Instant::now() + Duration::from_secs(3),
                || Ok(instruction(&"c".repeat(64))), "game_12345678", &"a".repeat(64),
                |_, _, _| panic!("must not persist an unproven STOP"),
            );
            assert!(outcome.is_err());
            assert!(finished.try_recv().is_ok());
        }
    }

    #[test]
    fn completed_move_is_discarded_on_coordinator_error() {
        let outcome = supervise(
            thread::spawn(|| "unsubmitted move"), &|| Ok(()),
            &AtomicBool::new(false), Instant::now() + Duration::from_secs(3),
            || Err("coordinator unavailable".into()), "game_12345678", &"a".repeat(64),
            |_, _, _| panic!("must not persist an unproven STOP"),
        );
        assert!(outcome.is_err());
    }
}
