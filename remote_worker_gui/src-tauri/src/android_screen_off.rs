//! Issue #1039: native stand-in for the page while the screen is off.
//!
//! The page's timers stop when Android hides it, although the "Działaj w tle"
//! service keeps the process, its engines and its network going. The page
//! stays in charge while it is awake. When it falls silent, two native threads
//! go on with the same two calls: one job step and one panel poll. A job step
//! runs under one lock, so the page and the stand-in never work at once.
use serde_json::{json, Value};

pub(crate) type Outcome = Result<Value, String>;

/// The page asks every 7 seconds; this long without it means it sleeps.
const PAGE_SILENT_MS: u64 = 20_000;
/// The Arena waits 120 s for a report. Only the page can run most commands,
/// so it gets this long to wake up before they are refused.
const HOLD_MS: u64 = 90_000;
/// An update may be reported within 30 minutes.
const HOLD_LONG_MS: u64 = 1_500_000;

/// What the stand-in does with one collected panel command.
#[derive(Debug, PartialEq)]
pub(crate) enum Answer {
    Report(Option<&'static str>),
    /// Download or remove a model now, without the page.
    Model,
    /// Kept for the page.
    Held,
}

#[derive(Default)]
pub(crate) struct State {
    who: Option<(String, String)>,
    /// Jobs are being taken, whoever asks for them.
    jobs: bool,
    /// Switched on by a panel Start that the page has not seen yet.
    started: bool,
    /// The page's last word on "Pozwól sterować z panelu".
    allowed: bool,
    /// When Stop was last pressed on the phone; it beats an older waiting Start.
    stopped_at: Option<u64>,
    /// Why the stand-in stopped; the page gets it as the answer to its next step.
    halted: Option<Outcome>,
    held: Option<(Value, u64)>,
    /// A model command runs without the page.
    model: bool,
    page_step: u64,
    page_poll: u64,
}

/// The same outcomes after which the page stops taking jobs.
fn ends_jobs(outcome: &Outcome) -> bool {
    match outcome {
        Err(_) => true,
        Ok(value) => matches!(value["state"].as_str(), Some("stop_report_delivered" | "engine_disabled" | "stopped")),
    }
}

impl State {
    fn is(&self, server: &str, worker: &str) -> bool {
        self.who.as_ref().is_some_and(|(s, w)| s == server && w == worker)
    }

    fn bind(&mut self, server: &str, worker: &str) {
        if !self.is(server, worker) {
            *self = Self { who: Some((server.into(), worker.into())), ..Self::default() };
        }
    }

    /// The page wants a step, so jobs are on, unless the stand-in has stopped meanwhile.
    pub(crate) fn page_step_begins(&mut self, server: &str, worker: &str, now: u64) {
        self.bind(server, worker);
        self.page_step = now;
        if self.halted.is_none() { self.jobs = true; self.started = false; }
    }

    /// After waiting for the lock: an answer to give instead of a new step.
    pub(crate) fn page_step_refused(&mut self, server: &str, worker: &str) -> Option<Outcome> {
        if let Some(outcome) = self.halted.take() { return Some(outcome); }
        (!self.jobs || !self.is(server, worker)).then(|| Ok(json!({"state": "stopped"})))
    }

    pub(crate) fn page_step_ends(&mut self, outcome: &Outcome, now: u64) {
        self.page_step = now;
        if ends_jobs(outcome) { self.jobs = false; }
    }

    /// `pressed` = Stop on the phone; otherwise the page stopped for its own reason.
    pub(crate) fn page_stops(&mut self, pressed: bool, now: u64) {
        self.jobs = false;
        self.started = false;
        self.halted = None;
        if pressed { self.stopped_at = Some(now); }
    }

    pub(crate) fn step_due(&self, now: u64) -> Option<(String, String)> {
        (self.jobs && now.saturating_sub(self.page_step) >= PAGE_SILENT_MS).then(|| self.who.clone())?
    }

    /// Returns true when jobs have ended.
    pub(crate) fn step_ends(&mut self, server: &str, worker: &str, outcome: Outcome) -> bool {
        // A Stop or another Worker identity that came meanwhile wins.
        if !self.jobs || !self.is(server, worker) || !ends_jobs(&outcome) { return false; }
        self.jobs = false;
        self.started = false;
        self.halted = Some(outcome);
        true
    }

    /// The page polls: it first gets a command that waited for it.
    pub(crate) fn page_poll_begins(&mut self, server: &str, worker: &str, allowed: bool, now: u64) -> Option<Value> {
        self.bind(server, worker);
        self.page_poll = now;
        self.allowed = allowed;
        let held = self.held.take()?;
        allowed.then_some(held.0)
    }

    /// `asked` = when the poll began. Adds `started` when jobs were switched on without the page.
    pub(crate) fn page_poll_ends(&mut self, mut answer: Value, asked: u64, now: u64) -> Value {
        self.page_poll = now;
        self.nothing_waits(&answer, asked);
        if self.started && self.allowed { answer["started"] = json!(true); }
        answer
    }

    /// Nothing was waiting after the Stop, so a later Start is a new one.
    fn nothing_waits(&mut self, answer: &Value, asked: u64) {
        if answer["state"] == "none" && self.stopped_at.is_some_and(|at| at < asked) { self.stopped_at = None; }
    }

    pub(crate) fn poll_due(&self, now: u64) -> Option<(String, String)> {
        (self.allowed && now.saturating_sub(self.page_poll) >= PAGE_SILENT_MS).then(|| self.who.clone())?
    }

    /// `busy` = another local operation runs and it is not a job step.
    pub(crate) fn command(&mut self, command: &Value, busy: bool, asked: u64, now: u64) -> Option<Answer> {
        self.nothing_waits(command, asked);
        if command["state"] != "command" { return None; }
        // The Arena keeps one command at a time, so a new one replaces the held one.
        self.held = None;
        Some(match command["kind"].as_str() {
            Some("stop") => {
                if self.jobs { self.halted = Some(Ok(json!({"state": "stopped"}))); }
                self.jobs = false;
                self.started = false;
                Answer::Report(None)
            }
            Some("start") if self.stopped_at.is_some() => Answer::Report(Some("stopped_on_phone")),
            Some("start") if !self.jobs && (busy || self.model) => Answer::Report(Some("busy")),
            Some("start") => {
                if !self.jobs { self.jobs = true; self.started = true; self.halted = None; }
                Answer::Report(None)
            }
            Some("download" | "remove") if self.jobs || self.model || busy => Answer::Report(Some("busy")),
            Some("download" | "remove") => { self.model = true; Answer::Model }
            // The poll itself was accepted with this phone's token.
            Some("connect") => Answer::Report(None),
            _ => { self.held = Some((command.clone(), now)); Answer::Held }
        })
    }

    pub(crate) fn model_ends(&mut self) { self.model = false; }

    /// A held command whose time is up: it must be refused, not lost.
    pub(crate) fn overdue(&mut self, now: u64) -> Option<Value> {
        let (command, since) = self.held.as_ref()?;
        let limit = if command["kind"] == "update" { HOLD_LONG_MS } else { HOLD_MS };
        if now.saturating_sub(*since) < limit { return None; }
        self.held.take().map(|(command, _)| command)
    }
}

#[cfg(target_os = "android")]
mod live {
    use super::*;
    use std::sync::{Mutex, MutexGuard, Once, OnceLock};
    use std::time::{Duration, Instant};

    static STATE: Mutex<Option<State>> = Mutex::new(None);
    /// For the download progress events of the page.
    static APP: OnceLock<tauri::AppHandle> = OnceLock::new();
    static STEP: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
    const TICK: Duration = Duration::from_secs(7);
    const WAKE_UP: &str = "Aplikacja jest uśpiona. Otwórz Workera na telefonie i wyślij polecenie jeszcze raz.";

    /// Counted from the first use, one second ahead so that 0 always means "never".
    fn now() -> u64 {
        static START: OnceLock<Instant> = OnceLock::new();
        START.get_or_init(Instant::now).elapsed().as_millis() as u64 + PAGE_SILENT_MS
    }

    fn with<T>(action: impl FnOnce(&mut State) -> T) -> T {
        let mut state: MutexGuard<'_, Option<State>> = STATE.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        action(state.get_or_insert_with(State::default))
    }

    /// One job step asked for by the page.
    pub(crate) async fn page_step(server: String, worker: String) -> Outcome {
        start_threads();
        with(|s| s.page_step_begins(&server, &worker, now()));
        // A step of the stand-in finishes first; the page shows "liczy" meanwhile.
        let _turn = STEP.lock().await;
        if let Some(outcome) = with(|s| s.page_step_refused(&server, &worker)) { return outcome; }
        let outcome = crate::run_phone_step(server, worker).await;
        with(|s| s.page_step_ends(&outcome, now()));
        outcome
    }

    pub(crate) fn page_stops(pressed: bool) { with(|s| s.page_stops(pressed, now())); }

    pub(crate) async fn page_poll(app: tauri::AppHandle, server: String, worker: String, allowed: bool) -> Outcome {
        let _ = APP.set(app);
        start_threads();
        let asked = now();
        let answer = match with(|s| s.page_poll_begins(&server, &worker, allowed, asked)) {
            Some(held) => held,
            None => crate::ask_panel_command(&server, &worker, allowed).await?,
        };
        Ok(with(|s| s.page_poll_ends(answer, asked, now())))
    }

    fn start_threads() {
        static ONCE: Once = Once::new();
        ONCE.call_once(|| {
            // Two, so that a panel Stop is collected during a long move.
            for (name, work) in [("screen-off-jobs", job_tick as fn()), ("screen-off-panel", panel_tick as fn())] {
                let _ = std::thread::Builder::new().name(name.into()).spawn(move || loop {
                    std::thread::sleep(TICK);
                    // One bad round must not end the stand-in for good.
                    let _ = std::panic::catch_unwind(work);
                });
            }
        });
    }

    fn service_runs() -> bool { crate::android_background::running() == Ok(true) }

    fn job_tick() {
        let Some((server, worker)) = with(|s| s.step_due(now())) else { return };
        if !service_runs() { return; }
        let Ok(_turn) = STEP.try_lock() else { return };
        // Asked again under the lock: the page may have woken up or stopped.
        if with(|s| s.step_due(now())) != Some((server.clone(), worker.clone())) { return; }
        let _ = crate::android_background::show_status("Worker pracuje w tle", "Odbiera zadania Areny.");
        let outcome = tauri::async_runtime::block_on(crate::run_phone_step(server.clone(), worker.clone()));
        if with(|s| s.step_ends(&server, &worker, outcome)) {
            let _ = crate::android_background::show_status("Zadania zatrzymane", "Otwórz Workera, aby zobaczyć przyczynę.");
        }
    }

    fn panel_tick() {
        let Some((server, worker)) = with(|s| s.poll_due(now())) else { return };
        if !service_runs() { return; }
        tauri::async_runtime::block_on(async {
            if let Some(late) = with(|s| s.overdue(now())) {
                report(&server, &worker, &late, Some("busy"), Some(WAKE_UP)).await;
            }
            let asked = now();
            // No network: the next round tries again.
            let Ok(command) = crate::ask_panel_command(&server, &worker, true).await else { return };
            // A job step holds both; anything else holds only the local operation.
            let busy = STEP.try_lock().is_ok_and(|_turn| crate::android_local_llama::acquire_supervisor_recovery().is_err());
            match with(|s| s.command(&command, busy, asked, now())) {
                Some(Answer::Report(reason)) => report(&server, &worker, &command, reason, None).await,
                // Apart from this thread, so that a Stop is still collected during a long download.
                Some(Answer::Model) => { tauri::async_runtime::spawn(async move {
                    let result = run_model(&server, &worker, &command).await;
                    with(|s| s.model_ends());
                    let (reason, detail) = match result {
                        Ok(reason) => (reason, None),
                        Err(error) => (Some("failed"), Some(error.chars().take(200).collect::<String>())),
                    };
                    report(&server, &worker, &command, reason, detail.as_deref()).await;
                }); }
                Some(Answer::Held) | None => {}
            }
        });
    }

    /// The same checks and native commands as the page's `runModelCommand`.
    async fn run_model(server: &str, worker: &str, command: &Value) -> Result<Option<&'static str>, String> {
        // A move that was being computed at the Stop finishes first.
        drop(STEP.lock().await);
        if command["kind"] == "remove" {
            let id = command["command_id"].as_str().ok_or("Nieprawidłowe polecenie")?;
            crate::remove_phone_model(id.to_owned()).await?;
            return Ok(None);
        }
        let (Some(model), Some(version)) = (command["model_id"].as_u64(), command["version_id"].as_u64())
            else { return Err("Nieprawidłowy model".into()) };
        if crate::android_model_quic::active_network_is_metered()? { return Ok(Some("no_wifi")); }
        let app = APP.get().ok_or("Aplikacja nie jest gotowa")?.clone();
        let _ = crate::android_background::show_status("Pobieranie modelu", "Polecenie z panelu Areny.");
        let outcome = crate::download_phone_model(app, server.into(), worker.into(), model, version).await;
        let _ = crate::android_background::show_status("Worker pracuje w tle",
            if outcome.is_ok() { "Model pobrany." } else { "Pobieranie modelu nieudane." });
        outcome.map(|_| None)
    }

    async fn report(server: &str, worker: &str, command: &Value, reason: Option<&str>, detail: Option<&str>) {
        let Some(id) = command["command_id"].as_str() else { return };
        let _ = crate::android_update_coordinator::report_panel_command(
            server, worker, id, reason.map(str::to_owned), detail.map(str::to_owned), false).await;
    }
}
#[cfg(target_os = "android")]
pub(crate) use live::*;

#[cfg(test)]
mod tests {
    use super::*;

    const S: &str = "https://arena.test";
    const LATER: u64 = 1_000_000;

    fn command(kind: &str) -> Value { json!({"state": "command", "command_id": "a".repeat(32), "kind": kind}) }
    fn playing() -> State {
        let mut state = State::default();
        state.page_poll_begins(S, "w", true, 1000);
        state.page_step_begins(S, "w", 1000);
        assert_eq!(state.page_step_refused(S, "w"), None);
        state.page_step_ends(&Ok(json!({"state": "ready"})), 2000);
        state
    }

    #[test]
    fn stands_in_only_for_a_silent_page_that_takes_jobs() {
        let mut state = playing();
        assert_eq!(state.step_due(2000 + PAGE_SILENT_MS - 1), None);
        assert_eq!(state.step_due(2000 + PAGE_SILENT_MS), Some((S.into(), "w".into())));
        assert!(state.poll_due(LATER).is_some());
        state.page_stops(true, 3000);
        assert_eq!(state.step_due(LATER), None);
        state.page_poll_begins(S, "w", false, 3000);
        assert_eq!(state.poll_due(LATER), None);
        assert_eq!(State::default().step_due(LATER), None);
    }

    #[test]
    fn page_learns_once_why_jobs_stopped_without_it() {
        let mut state = playing();
        assert!(!state.step_ends(S, "w", Ok(json!({"state": "arena_unreachable"}))));
        assert!(state.step_ends(S, "w", Err("insufficient_memory".into())));
        assert_eq!(state.step_due(LATER), None);
        state.page_step_begins(S, "w", LATER);
        assert_eq!(state.page_step_refused(S, "w"), Some(Err("insufficient_memory".into())));
        // The person fixes it and presses Start.
        state.page_step_begins(S, "w", LATER);
        assert_eq!(state.page_step_refused(S, "w"), None);
    }

    #[test]
    fn stop_pressed_while_waiting_starts_no_new_step() {
        let mut state = playing();
        state.page_step_begins(S, "w", 3000);
        state.page_stops(true, 3500);
        assert_eq!(state.page_step_refused(S, "w"), Some(Ok(json!({"state": "stopped"}))));
        // The running step's error comes after the Stop and is not kept for later.
        assert!(!state.step_ends(S, "w", Err("x".into())));
        assert!(state.halted.is_none());
    }

    #[test]
    fn panel_stop_and_start_work_without_the_page() {
        let mut state = playing();
        assert_eq!(state.command(&command("stop"), false, LATER, LATER), Some(Answer::Report(None)));
        assert_eq!(state.step_due(LATER), None);
        assert_eq!(state.command(&command("start"), true, LATER, LATER), Some(Answer::Report(Some("busy"))));
        assert_eq!(state.command(&command("start"), false, LATER, LATER), Some(Answer::Report(None)));
        assert!(state.step_due(LATER).is_some());
        // The page is told until it takes jobs itself.
        assert_eq!(state.page_poll_ends(json!({"state": "none"}), LATER, LATER)["started"], true);
        state.page_step_begins(S, "w", LATER);
        assert!(state.page_poll_ends(json!({"state": "none"}), LATER, LATER).get("started").is_none());
    }

    #[test]
    fn stop_on_the_phone_beats_a_start_that_already_waited() {
        let mut state = playing();
        state.page_stops(true, 5000);
        assert_eq!(state.command(&command("start"), false, 6000, 6000), Some(Answer::Report(Some("stopped_on_phone"))));
        // A poll sent before the Stop proves nothing.
        state.command(&json!({"state": "none"}), false, 4000, 6000);
        assert!(state.stopped_at.is_some());
        state.command(&json!({"state": "none"}), false, 7000, 7000);
        assert_eq!(state.command(&command("start"), false, 8000, 8000), Some(Answer::Report(None)));
        assert!(state.step_due(LATER).is_some());
    }

    #[test]
    fn other_commands_wait_for_the_page_and_are_refused_in_time() {
        let mut state = playing();
        assert_eq!(state.command(&command("speed"), false, 1000, 1000), Some(Answer::Held));
        assert_eq!(state.overdue(1000 + HOLD_MS - 1), None);
        assert_eq!(state.overdue(1000 + HOLD_MS), Some(command("speed")));
        assert_eq!(state.overdue(LATER), None);
        state.command(&command("update"), false, 1000, 1000);
        assert_eq!(state.overdue(1000 + HOLD_MS), None);
        assert_eq!(state.page_poll_begins(S, "w", true, 2000), Some(command("update")));
        assert_eq!(state.page_poll_begins(S, "w", true, 2000), None);
        // A Stop replaces it, and a switched-off control drops it.
        state.command(&command("update"), false, 1000, 1000);
        state.command(&command("stop"), false, 1000, 1000);
        assert!(state.held.is_none());
        state.command(&command("update"), false, 1000, 1000);
        assert_eq!(state.page_poll_begins(S, "w", false, 2000), None);
    }

    #[test]
    fn model_commands_run_without_the_page() {
        for kind in ["download", "remove"] {
            let mut state = playing();
            // A phone that takes jobs refuses, like the page.
            assert_eq!(state.command(&command(kind), false, LATER, LATER), Some(Answer::Report(Some("busy"))));
            state.command(&command("stop"), false, LATER, LATER);
            assert_eq!(state.command(&command(kind), true, LATER, LATER), Some(Answer::Report(Some("busy"))));
            assert_eq!(state.command(&command(kind), false, LATER, LATER), Some(Answer::Model));
            assert!(state.held.is_none());
        }
    }

    #[test]
    fn nothing_else_starts_until_the_model_command_ends() {
        let mut state = playing();
        state.command(&command("stop"), false, LATER, LATER);
        state.command(&command("download"), false, LATER, LATER);
        for kind in ["start", "download", "remove"] {
            assert_eq!(state.command(&command(kind), false, LATER, LATER), Some(Answer::Report(Some("busy"))));
        }
        assert_eq!(state.command(&command("stop"), false, LATER, LATER), Some(Answer::Report(None)));
        state.model_ends();
        assert_eq!(state.command(&command("start"), false, LATER, LATER), Some(Answer::Report(None)));
    }

    #[test]
    fn another_worker_identity_starts_clean() {
        let mut state = playing();
        state.page_poll_begins(S, "other", true, 3000);
        assert_eq!(state.step_due(LATER), None);
        assert!(!state.step_ends(S, "w", Err("late".into())));
        assert!(state.halted.is_none());
    }
}
