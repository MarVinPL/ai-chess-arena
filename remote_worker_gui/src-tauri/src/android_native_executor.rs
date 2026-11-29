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

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use crate::android_llama_runtime::{load_verified_embedded_model, EngineControl};
    use crate::android_model_source::{bind_approved_model_to_job, ApprovedGguf};
    use crate::android_native_stop_outbox::StopOutbox;
    use std::future::Future;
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
        Move(String),
        StopRecorded,
    }

    struct CancelWaiter(Arc<AtomicBool>);
    impl Drop for CancelWaiter {
        fn drop(&mut self) {
            self.0.store(true, Ordering::Release);
        }
    }

    /// Called only after bound coordinator authentication and v4 admission.
    /// The caller supplies the already-verified server assignment, approved
    /// metadata and a nonce-bound STOP poll for the same credential/origin.
    /// The outcome never sends a result, acknowledges STOP or grants readiness.
    pub(crate) async fn run<P, F>(
        base: String,
        worker_id: String,
        assignment: serde_json::Value,
        model: ApprovedGguf,
        mut poll: P,
    ) -> Result<Outcome, String>
    where
        P: FnMut() -> F + Send + 'static,
        F: Future<Output = Result<StopInstruction, String>>,
    {
        let job: Job = serde_json::from_value(assignment)
            .map_err(|_| "Nieprawidłowy przydział wykonawcy v4")?;
        if job.version != 4 || !crate::android_model_cache::valid_digest(&job.lease_token)
            || !(1..=600).contains(&job.timeout_seconds) || !(1..=1024).contains(&job.max_tokens)
        {
            return Err("Nieprawidłowa dzierżawa lub limity v4".into());
        }
        bind_approved_model_to_job(&job.model_sha256, &model)?;
        let mut permit = crate::android_local_llama::acquire_native_generation()?;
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
            let deadline = Instant::now() + Duration::from_secs(job.timeout_seconds);
            let mut read_pause = || {
                let poll_deadline = deadline.min(Instant::now() + Duration::from_secs(5));
                runtime.block_on(async {
                    tokio::time::timeout_at(poll_deadline.into(), poll()).await
                        .map_err(|_| "Przekroczono czas odczytu polecenia STOP".to_owned())?
                })
            };
            if !matches!(read_pause()?, StopInstruction::None) || cancelled.load(Ordering::Acquire)
                || Instant::now() >= deadline
            {
                return Err("Arena lub aplikacja wstrzymała uruchomienie modelu".into());
            }
            let control = EngineControl::begin(&permit)?;
            let signal = || control.stop();
            let owner = thread::Builder::new().name("arena-llama".into())
                .spawn(move || {
                    let engine = load_verified_embedded_model(&model.sha256, model.size_bytes)?;
                    engine.propose_uci(&job.fen, &job.legal_moves, job.max_tokens)
                }).map_err(|_| "Nie można uruchomić wątku llama.cpp")?;
            let result = supervise(
                owner, &signal, &cancelled, deadline, read_pause,
                &job.job_id, &job.lease_token,
                |engine, sent, request| StopOutbox::persist_after_join(
                    &mut permit, engine, sent, Ok(request), &base, &worker_id,
                    &job.job_id, &job.lease_token,
                ),
            )?;
            match result {
                Supervised::Finished(move_result) => move_result.map(Outcome::Move),
                Supervised::StopRecorded => Ok(Outcome::StopRecorded),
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
