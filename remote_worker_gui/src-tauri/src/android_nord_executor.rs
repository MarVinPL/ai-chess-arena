//! Issue #869 (E3): runs one v5 Arena job on the packaged nord engine.
//!
//! Same coordinator contract as the v4 native path: exact assignment, STOP
//! polling with the lease digest, durable STOP report, fenced result. The
//! engine is loaded for one move (about 25 s) and reaped before the move is
//! sent: it holds about 5 GB of RAM, which the opponent model on the same
//! phone needs. Reaping after a STOP, error or timeout is also the quiescence
//! proof before a STOP report is written.
use crate::android_native_executor::{exact_v5_nord_job, pause_with_assignment_check, stop_for_lease, Outcome};
use crate::android_native_stop_outbox::StopOutbox;
use crate::android_nord_engine::{EngineSettings, KillHandle, NordEngine, Tokenizer};
use crate::android_update_coordinator::{self as coordinator, StopInstruction};
use sha2::{Digest, Sha256};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

struct Session { engine: NordEngine, tok: Tokenizer }

#[derive(serde::Deserialize)]
struct Job {
    version: u64,
    job_id: String,
    lease_token: String,
    engine_id: String,
    fen: String,
    legal_moves: Vec<String>,
    max_tokens: u64,
    timeout_seconds: u64,
}

struct CancelWaiter(Arc<AtomicBool>);
impl Drop for CancelWaiter {
    fn drop(&mut self) { self.0.store(true, Ordering::Release); }
}

fn start_session(engine: &PathBuf, pack: &PathBuf, deadline: Instant,
                 kill: &Mutex<Option<KillHandle>>, cancelled: &AtomicBool) -> Result<Session, String> {
    let tok = Tokenizer::from_gguf(&pack.join("vocab-qwen4.gguf"))?;
    let left = deadline.saturating_duration_since(Instant::now());
    let engine = NordEngine::start(engine, pack, &EngineSettings::default(), left)?;
    *kill.lock().map_err(|_| "Stan silnika nord niedostępny")? = Some(engine.kill_handle());
    if cancelled.load(Ordering::Acquire) {
        let _ = engine.shutdown();
        return Err("Wykonanie anulowane".into());
    }
    Ok(Session { engine, tok })
}

pub(crate) async fn run(
    base: String, worker_id: String,
    mut permit: crate::android_local_llama::LocalGenerationPermit,
    credential: tokio::sync::RwLockReadGuard<'static, ()>,
    reply: serde_json::Value, engine_path: PathBuf, pack_root: PathBuf,
) -> Result<Outcome, String> {
    let token = crate::token_entry()?.get_password(&base, &worker_id)?;
    if StopOutbox.drain_pending(&permit, &base, &worker_id, &token).await? {
        return Ok(Outcome::StopReportDelivered);
    }
    if crate::android_update_recovery::load_pending()?.is_some()
        || crate::android_update_install_journal::load()?.is_some() {
        return Err("Aktualizacja APK blokuje inferencję".into());
    }
    let expected = exact_v5_nord_job(&reply, None)?;
    let assignment = exact_v5_nord_job(
        &coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?, Some(&expected))?;
    let job: Job = serde_json::from_value(assignment.clone()).map_err(|_| "Nieprawidłowy przydział v5")?;
    if job.version != 5 || job.engine_id != "nord" || !crate::android_model_cache::valid_digest(&job.lease_token)
        || !(1..=600).contains(&job.timeout_seconds) || !(1..=1024).contains(&job.max_tokens)
        || job.legal_moves.is_empty() {
        return Err("Nieprawidłowa dzierżawa lub limity v5".into());
    }
    if !crate::android_nord_pack::is_complete(&pack_root) {
        return Err("Pakiet Qwen4 nie jest pobrany i sprawdzony".into());
    }
    if StopOutbox.load().map_err(|_| "Dziennik STOP niedostępny")?.is_some() {
        return Err("Worker wymaga uzgodnienia przed rozpoczęciem inferencji".into());
    }

    let cancelled = Arc::new(AtomicBool::new(false));
    let _waiter = CancelWaiter(Arc::clone(&cancelled));
    let runtime = tokio::runtime::Handle::current();
    tauri::async_runtime::spawn_blocking(move || {
        let _credential = credential;
        let deadline = Instant::now() + Duration::from_secs(job.timeout_seconds);
        let read_pause_once = || {
            // A loading engine saturates the phone; 5 s was once too short.
            let poll_deadline = deadline.min(Instant::now() + Duration::from_secs(15));
            runtime.block_on(async {
                tokio::time::timeout_at(poll_deadline.into(), pause_with_assignment_check(
                    || coordinator::poll_pause_instruction(&base, &worker_id, &token),
                    || async {
                        exact_v5_nord_job(&coordinator::fetch_native_inference_job(&base, &worker_id, &token).await?, Some(&assignment))?;
                        Ok(())
                    },
                )).await.map_err(|_| "Przekroczono czas odczytu polecenia STOP".to_owned())?
            })
        };
        // #1039: a lost connection does not throw the move away.
        let read_pause = || crate::arena_link::patient(
            deadline, &cancelled, Duration::from_secs(2), &read_pause_once);
        if !matches!(read_pause()?, StopInstruction::None) || cancelled.load(Ordering::Acquire) {
            return Err("Arena lub aplikacja wstrzymała uruchomienie modelu".into());
        }
        let digest = crate::hexfmt::hex(Sha256::digest(job.lease_token.as_bytes()));
        let kill: Arc<Mutex<Option<KillHandle>>> = Arc::new(Mutex::new(None));
        let stop = Arc::new(AtomicBool::new(false));
        let (owner_kill, owner_stop, owner_cancel) = (Arc::clone(&kill), Arc::clone(&stop), Arc::clone(&cancelled));
        let (engine_path, pack_root) = (engine_path.clone(), pack_root.clone());
        let (fen, legal) = (job.fen.clone(), job.legal_moves.clone());
        let owner = thread::Builder::new().name("arena-nord".into()).spawn(move || -> Result<String, String> {
            let mut session = start_session(&engine_path, &pack_root, deadline, &owner_kill, &owner_stop)?;
            if owner_stop.load(Ordering::Acquire) || owner_cancel.load(Ordering::Acquire) {
                let _ = session.engine.shutdown();
                return Err("Wykonanie anulowane".into());
            }
            let left = deadline.saturating_duration_since(Instant::now());
            let answer = session.engine.propose_arena_uci(&session.tok, &fen, &legal, left);
            // Free the RAM before the move is sent: the Arena asks the other
            // model for its move right after. A failed reap shows in quiesced().
            let _ = session.engine.shutdown();
            answer.map(|(uci, _stats)| uci)
        }).map_err(|_| "Nie można uruchomić wątku silnika nord")?;
        let signal = || -> Result<(), String> {
            stop.store(true, Ordering::Release);
            match kill.lock().map_err(|_| "Stan silnika nord niedostępny")?.as_ref() {
                Some(handle) => handle.kill(),
                None => Ok(()),
            }
        };
        // Reaped, or never started: no engine process can still write.
        let quiesced = || -> Result<(), String> {
            match kill.lock().map_err(|_| "Stan silnika nord niedostępny")?.as_ref() {
                Some(handle) if !handle.reaped() => Err("Niepotwierdzone zatrzymanie silnika nord".into()),
                _ => Ok(()),
            }
        };
        // Supervise: poll STOP every second until the owner finishes.
        let stop_request = loop {
            let finished = owner.is_finished();
            match read_pause().and_then(|instruction| stop_for_lease(instruction, &job.job_id, &digest)) {
                Ok(Some(request)) => break Some(request),
                Ok(None) => {}
                Err(error) => {
                    // The phone goes on taking jobs after some errors, so the
                    // engine of this move must be gone before the next one.
                    let _ = signal();
                    let _ = owner.join();
                    quiesced()?;
                    return Err(error);
                }
            }
            if finished { break None; }
            if cancelled.load(Ordering::Acquire) || Instant::now() >= deadline {
                let _ = signal();
                let _ = owner.join();
                let _ = quiesced();
                return Err("Przerwano lokalne wykonanie lub upłynął jego czas".into());
            }
            thread::sleep(Duration::from_secs(1).min(deadline.saturating_duration_since(Instant::now())));
        };
        let deliver_stop = |permit: &crate::android_local_llama::LocalGenerationPermit| {
            if runtime.block_on(StopOutbox.drain_pending(permit, &base, &worker_id, &token))? {
                Ok(Outcome::StopReportDelivered)
            } else {
                Err("Missing persisted STOP".into())
            }
        };
        if let Some(request) = stop_request {
            let sent = signal();
            StopOutbox::persist_after_nord_join(&mut permit, owner, sent, Ok(request), quiesced,
                &base, &worker_id, &job.job_id, &job.lease_token)?;
            return deliver_stop(&permit);
        }
        let uci = owner.join().map_err(|_| "Błąd wątku silnika nord".to_string())??;
        // A STOP observed after the move wins over the unsent move.
        let late_stop = |permit: &mut crate::android_local_llama::LocalGenerationPermit| -> Result<bool, String> {
            match stop_for_lease(read_pause()?, &job.job_id, &digest)? {
                Some(request) => {
                    StopOutbox::persist_after_nord_finished(permit, quiesced, &base, &worker_id,
                        &job.job_id, &request, &job.lease_token)?;
                    Ok(true)
                }
                None => Ok(false),
            }
        };
        if late_stop(&mut permit)? { return deliver_stop(&permit); }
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
                if Instant::now() < deadline && late_stop(&mut permit)? { return deliver_stop(&permit); }
                Err(error)
            }
        }
    }).await.map_err(|_| "Błąd nadzorcy silnika nord".to_owned())?
}
