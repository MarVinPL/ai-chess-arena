//! Issue #1083: silences and move times for the sleep diary (WorkerSleepDiary.kt).
//!
//! Three things can silence a phone, and the Arena cannot tell them apart. Here
//! two clocks can: one counts while the processor sleeps, the other does not.
//! Slept through = Android ignored the processor lock. Awake with failed polls =
//! no network. Awake without any poll = the system froze the app.
use serde_json::{json, Value};

/// A silence worth a line; the page's normal hand-over takes up to 29 s.
const GAP_MS: u64 = 45_000;
/// A contact is noted this often, as proof that the phone answered, also in Doze.
const TICK_MS: u64 = 300_000;
/// Shorter job steps only asked the Arena and computed nothing.
const STEP_MS: u64 = 5_000;
/// After a refusal, for example from an older Arena that does not know the diary.
const RETRY_MS: u64 = 600_000;

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct Clocks {
    /// Milliseconds since the phone started, sleep included.
    pub(crate) total: u64,
    /// The same without the time when the processor slept.
    pub(crate) awake: u64,
}

impl Clocks {
    /// Time since `earlier` and how much of it the processor slept.
    fn since(self, earlier: Clocks) -> (u64, u64) {
        let total = self.total.saturating_sub(earlier.total);
        (total, total.saturating_sub(self.awake.saturating_sub(earlier.awake)))
    }
}

#[derive(Default)]
pub(crate) struct Contacts {
    last: Option<Clocks>,
    failed: u64,
    ticked: Option<u64>,
    retry_at: u64,
}

impl Contacts {
    /// One finished poll; returns the line it deserves.
    pub(crate) fn polled(&mut self, ok: bool, now: Clocks) -> Option<(&'static str, Value)> {
        if !ok {
            self.failed += 1;
            return None;
        }
        let failed = std::mem::take(&mut self.failed);
        let gap = self.last.replace(now).map(|last| now.since(last));
        if let Some((ms, asleep)) = gap.filter(|(ms, _)| *ms >= GAP_MS) {
            self.ticked = Some(now.total);
            return Some(("gap", json!({"ms": ms, "asleep_ms": asleep, "failed": failed})));
        }
        if self.ticked.is_some_and(|at| now.total.saturating_sub(at) < TICK_MS) { return None; }
        self.ticked = Some(now.total);
        Some(("tick", json!({})))
    }

    /// The person switched polling off; that silence means nothing.
    pub(crate) fn paused(&mut self) {
        *self = Self { retry_at: self.retry_at, ..Self::default() };
    }

    pub(crate) fn may_send(&self, now: Clocks) -> bool { now.total >= self.retry_at }
    pub(crate) fn refused(&mut self, now: Clocks) { self.retry_at = now.total + RETRY_MS; }
}

/// The line of one job step, if it computed something.
pub(crate) fn step_line(begun: Clocks, ended: Clocks, ok: bool) -> Option<Value> {
    let (ms, asleep) = ended.since(begun);
    (ms >= STEP_MS).then(|| json!({"ms": ms, "asleep_ms": asleep, "ok": u8::from(ok)}))
}

/// Time of the newest line in a batch.
pub(crate) fn last_at(batch: &Value) -> Option<i64> {
    batch.as_array()?.iter().filter_map(|line| line["at"].as_i64()).max()
}

#[cfg(target_os = "android")]
mod live {
    use super::*;
    use crate::{android_nord_dm::with_app_class, jni_bridge::object_to_string};
    use jni::objects::JValue;
    use std::sync::Mutex;

    const CLASS: &str = "pl.marvin.aichessarena.worker.WorkerSleepDiary";
    const MISSING: &str = "Ta wersja nie prowadzi dziennika uśpienia";
    const FAILED: &str = "Dziennik uśpienia niedostępny";
    /// Eight lines and the credential stay under the Arena's 2048 bytes.
    const BATCH: i32 = 8;
    static CONTACTS: Mutex<Option<Contacts>> = Mutex::new(None);

    fn with<T>(action: impl FnOnce(&mut Contacts) -> T) -> T {
        let mut contacts = CONTACTS.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        action(contacts.get_or_insert_with(Contacts::default))
    }

    impl Clocks {
        pub(crate) fn now() -> Self {
            let read = |clock| {
                let mut time = libc::timespec { tv_sec: 0, tv_nsec: 0 };
                // SAFETY: a valid pointer to a local timespec; an error leaves zeros.
                unsafe { libc::clock_gettime(clock, &mut time) };
                time.tv_sec as u64 * 1000 + time.tv_nsec as u64 / 1_000_000
            };
            Self { total: read(libc::CLOCK_BOOTTIME), awake: read(libc::CLOCK_MONOTONIC) }
        }
    }

    fn note(kind: &str, extra: &Value) -> Result<(), String> {
        with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
            let (kind, extra) = (env.new_string(kind)?, env.new_string(extra.to_string())?);
            env.call_static_method(class, jni::jni_str!("note"),
                jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;)Z"),
                &[JValue::Object(context), JValue::Object(kind.as_ref()), JValue::Object(extra.as_ref())])?;
            Ok(())
        })
    }

    fn pending() -> Result<Value, String> {
        let text = with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
            let batch = env.call_static_method(class, jni::jni_str!("pending"),
                jni::jni_sig!("(Landroid/content/Context;I)Ljava/lang/String;"),
                &[JValue::Object(context), JValue::Int(BATCH)])?.l()?;
            Ok(object_to_string(env, batch)?)
        })?;
        serde_json::from_str(&text).map_err(|_| FAILED.into())
    }

    fn forget(up_to: i64) -> Result<(), String> {
        with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
            env.call_static_method(class, jni::jni_str!("forget"),
                jni::jni_sig!("(Landroid/content/Context;J)V"), &[JValue::Object(context), JValue::Long(up_to)])?;
            Ok(())
        })
    }

    async fn blocking<T: Send + 'static>(work: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
        tauri::async_runtime::spawn_blocking(work).await.map_err(|_| FAILED)?
    }

    fn watching() -> bool { crate::android_background::running() == Ok(true) }

    /// After every panel poll, by the page or its stand-in. Never fails the poll.
    pub(crate) async fn polled(server: &str, worker: &str, allowed: bool, ok: bool) {
        let now = Clocks::now();
        if !allowed || !watching() { return with(Contacts::paused); }
        if let Some((kind, extra)) = with(|c| c.polled(ok, now)) {
            let _ = blocking(move || note(kind, &extra)).await;
        }
        if ok && with(|c| c.may_send(now)) && send(server, worker).await.is_err() {
            with(|c| c.refused(now));
        }
    }

    /// One batch at most; the next poll takes the next one.
    async fn send(server: &str, worker: &str) -> Result<(), String> {
        let (base, id) = (server.to_owned(), worker.to_owned());
        // Without the person's consent the lines are not even kept for later.
        if !blocking(move || Ok(crate::android_telemetry::consented(&base, &id))).await? {
            return blocking(|| forget(i64::MAX)).await;
        }
        let batch = blocking(pending).await?;
        let Some(up_to) = last_at(&batch) else { return Ok(()) };
        crate::android_update_coordinator::send_sleep_diary(server, worker, batch).await?;
        blocking(move || forget(up_to)).await
    }

    /// After every job step.
    pub(crate) async fn step(begun: Clocks, ok: bool) {
        let Some(line) = step_line(begun, Clocks::now(), ok) else { return };
        if watching() { let _ = blocking(move || note("step", &line)).await; }
    }
}
#[cfg(target_os = "android")]
pub(crate) use live::*;

#[cfg(test)]
mod tests {
    use super::*;

    fn at(total: u64, awake: u64) -> Clocks { Clocks { total, awake } }

    #[test]
    fn a_silence_tells_sleep_from_lost_network_and_a_frozen_app() {
        let mut contacts = Contacts::default();
        assert_eq!(contacts.polled(true, at(0, 0)), Some(("tick", json!({}))));
        assert_eq!(contacts.polled(true, at(8_000, 8_000)), None);
        // The processor slept for all but 10 s.
        assert_eq!(contacts.polled(true, at(608_000, 18_000)),
            Some(("gap", json!({"ms": 600_000, "asleep_ms": 590_000, "failed": 0}))));
        // Awake, but no network.
        for _ in 0..3 { assert_eq!(contacts.polled(false, at(650_000, 60_000)), None); }
        assert_eq!(contacts.polled(true, at(668_000, 78_000)),
            Some(("gap", json!({"ms": 60_000, "asleep_ms": 0, "failed": 3}))));
        // Awake and not even trying.
        assert_eq!(contacts.polled(true, at(728_000, 138_000)),
            Some(("gap", json!({"ms": 60_000, "asleep_ms": 0, "failed": 0}))));
    }

    #[test]
    fn contact_is_noted_every_five_minutes_and_a_pause_is_no_silence() {
        let mut contacts = Contacts::default();
        let ticks = (0..=100u64).filter(|n| contacts.polled(true, at(n * 7_000, n * 7_000)).is_some()).count();
        assert_eq!(ticks, 3); // 0, 301 and 602 s
        contacts.refused(at(700_000, 700_000));
        contacts.paused();
        assert_eq!(contacts.polled(true, at(9_000_000, 9_000_000)), Some(("tick", json!({}))));
        assert!(!contacts.may_send(at(700_000 + RETRY_MS - 1, 0)));
        assert!(contacts.may_send(at(700_000 + RETRY_MS, 0)));
    }

    #[test]
    fn only_a_computing_step_gets_a_line() {
        assert_eq!(step_line(at(0, 0), at(4_999, 4_999), true), None);
        assert_eq!(step_line(at(1_000, 1_000), at(91_000, 61_000), false),
            Some(json!({"ms": 90_000, "asleep_ms": 30_000, "ok": 0})));
        assert_eq!(last_at(&json!([{"at": 5}, {"at": 7}])), Some(7));
        assert_eq!(last_at(&json!([])), None);
    }
}
