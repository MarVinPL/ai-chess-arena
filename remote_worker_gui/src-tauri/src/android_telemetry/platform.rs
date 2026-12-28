use super::*;
use crate::{
    android_update_coordinator::{random_nonce, system_unix_ms},
    credential_vault::coordinator_url,
};
use reqwest::Url;
use serde::de::DeserializeOwned;
use serde_json::json;
use std::{
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex, OnceLock,
    },
    time::{Duration, Instant},
};

const CONSENT: &str = "api/remote-workers/telemetry-consent";
const REPORT: &str = "api/remote-workers/telemetry-report";
static OPERATION: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
static CONTROL: Control = Control::new();
static VISIBLE: AtomicBool = AtomicBool::new(false);
static BLOCKED: AtomicBool = AtomicBool::new(false);
static SESSION: OnceLock<String> = OnceLock::new();
static CONSENT_COOLDOWN: Mutex<Option<Instant>> = Mutex::new(None);
static REPORT_COOLDOWN: Mutex<Option<Instant>> = Mutex::new(None);

pub(crate) fn pause() {
    // Overflow permanently fences the process rather than reusing a generation.
    if !CONTROL.stop() {
        BLOCKED.store(true, Ordering::Release);
    }
}
fn session() -> Result<&'static str, String> {
    if SESSION.get().is_none() {
        let _ = SESSION.set(random_nonce()?);
    }
    SESSION
        .get()
        .map(String::as_str)
        .ok_or_else(|| STATE_ERROR.into())
}
fn visible() -> bool {
    VISIBLE.load(Ordering::Acquire)
        && crate::android_resource_snapshot::foreground_now().unwrap_or(false)
}
fn active(control: u64) -> bool {
    CONTROL.active(control) && !BLOCKED.load(Ordering::Acquire)
}
fn state_file() -> Result<PathBuf, String> {
    Ok(crate::android_worker_token_store::journal_root()?.join("worker-telemetry-v1.json"))
}
fn persist(path: &std::path::Path, state: &State) -> Result<(), String> {
    journal::write(path, state, |_| Ok(())).inspect_err(|_| {
        BLOCKED.store(true, Ordering::Release);
        pause();
    })
}

fn load(path: &std::path::Path) -> Result<Option<State>, String> {
    journal::read(path).inspect_err(|_| {
        BLOCKED.store(true, Ordering::Release);
        pause();
    })
}

#[derive(Serialize)]
pub(crate) struct SharingStatus {
    state: &'static str,
    previous_binding_unresolved: bool,
}
fn status(state: &'static str, saved: Option<&State>) -> SharingStatus {
    SharingStatus {
        state,
        previous_binding_unresolved: saved.is_some_and(|s| s.previous_binding_unresolved),
    }
}
fn observed_status(state: &State) -> SharingStatus {
    let name = match state.mode {
        Mode::Off if state.epoch.is_some() => "off_confirmed",
        Mode::Off => "off_local",
        Mode::RevokePending => "revoke_pending",
        Mode::On
            if active(CONTROL.generation())
                && SESSION
                    .get()
                    .is_some_and(|id| state.can_report(&state.binding, id)) =>
        {
            "on"
        }
        _ => "uncertain",
    };
    status(name, Some(state))
}

/// Whether the person shares measurements with this Arena; only reads the journal.
/// Any doubt, also a stop still being written, means no.
pub(crate) fn consented(server: &str, worker_id: &str) -> bool {
    let (Ok(path), Ok(base)) = (state_file(), coordinator_url(server)) else { return false };
    !journal::stop_requested(&path) && matches!(journal::read(&path), Ok(Some(state))
        if state.mode == Mode::On && state.binding.worker_id == worker_id
            && state.binding.origin == base.origin().ascii_serialization())
}

async fn read_reply<T: DeserializeOwned>(mut response: reqwest::Response) -> Result<T, Failure> {
    if response.content_length().is_some_and(|len| len > 2048) {
        return Err(Failure::Invalid);
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| Failure::Retry)? {
        if chunk.len() > 2048 - bytes.len() {
            return Err(Failure::Invalid);
        }
        bytes.extend_from_slice(&chunk);
    }
    serde_json::from_slice(&bytes).map_err(|_| Failure::Invalid)
}

struct Connection {
    base: Url,
    binding: Binding,
    token: String,
    client: reqwest::Client,
}
impl Connection {
    // Caller holds the shared credential permit over all attempts.
    fn new(server: &str, worker_id: &str) -> Result<Self, String> {
        let base = coordinator_url(server)?;
        let (token, generation) = crate::token_entry()?.bound_password(server, worker_id)?;
        let binding = Binding {
            origin: base.origin().ascii_serialization(),
            worker_id: worker_id.into(),
            generation,
        };
        let client = crate::tls::client_builder()
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .timeout(Duration::from_secs(6))
            .build()
            .map_err(|_| "Nie można utworzyć połączenia HTTPS")?;
        Ok(Self {
            base,
            binding,
            token,
            client,
        })
    }
    async fn post<T: DeserializeOwned>(
        &self,
        route: &str,
        fields: &Value,
        allowed: impl Fn() -> bool,
    ) -> Result<(String, T), Failure> {
        let endpoint = self.base.join(route).map_err(|_| Failure::Invalid)?;
        if endpoint.origin() != self.base.origin() {
            return Err(Failure::Invalid);
        }
        let cooldown = if route == REPORT {
            &REPORT_COOLDOWN
        } else {
            &CONSENT_COOLDOWN
        };
        for delay in RETRY_DELAYS_MS {
            if delay > 0 {
                tokio::time::sleep(Duration::from_millis(delay)).await;
            }
            if !allowed() || !visible() {
                return Err(Failure::Paused);
            }
            if cooldown
                .lock()
                .map_err(|_| Failure::Invalid)?
                .is_some_and(|until| until > Instant::now())
            {
                return Err(Failure::Retry);
            }
            let nonce = random_nonce().map_err(|_| Failure::Invalid)?;
            let raw = request_body(fields, &self.binding.worker_id, &self.token, &nonce)?;
            // Recheck immediately before the send. An already sent request
            // may still commit remotely; no claim that cancellation undoes it.
            if !allowed() || !visible() {
                return Err(Failure::Paused);
            }
            match self
                .client
                .post(endpoint.clone())
                .header("Content-Type", "application/json")
                .body(raw)
                .send()
                .await
            {
                Ok(response) if response.status().as_u16() == 200 => {
                    match read_reply(response).await {
                        Ok(reply) => return Ok((nonce, reply)),
                        Err(Failure::Retry) => continue,
                        Err(other) => return Err(other),
                    }
                }
                Ok(response) => {
                    let failure = classify_status(response.status().as_u16());
                    if failure != Failure::Retry {
                        return Err(failure);
                    }
                    let wait = retry_after_ms(
                        response
                            .headers()
                            .get("Retry-After")
                            .and_then(|v| v.to_str().ok()),
                    );
                    if wait > 0 {
                        *cooldown.lock().map_err(|_| Failure::Invalid)? =
                            Some(Instant::now() + Duration::from_millis(wait));
                        return Err(Failure::Retry);
                    }
                }
                Err(_) => (),
            }
        }
        Err(Failure::Retry)
    }
    async fn consent(
        &self,
        fields: Value,
        allowed: impl Fn() -> bool,
    ) -> Result<ConsentReply, Failure> {
        let (nonce, reply) = self.post(CONSENT, &fields, allowed).await?;
        if !consent_matches(&reply, &self.binding.worker_id, &nonce) {
            return Err(Failure::Invalid);
        }
        Ok(reply)
    }
    async fn send(&self, report: &Report, control: u64) -> Result<(), Failure> {
        if serde_json::to_vec(&report.payload)
            .map_err(|_| Failure::Invalid)?
            .len()
            > 1400
        {
            return Err(Failure::Invalid);
        }
        let fields = serde_json::to_value(report).map_err(|_| Failure::Invalid)?;
        let (nonce, reply) = self.post(REPORT, &fields, || active(control)).await?;
        if !report_matches(&reply, report, &self.binding.worker_id, &nonce) {
            return Err(Failure::Invalid);
        }
        Ok(())
    }
}

async fn revoke(
    path: &std::path::Path,
    state: &mut State,
    conn: &Connection,
) -> Result<SharingStatus, String> {
    // No implicit consent to a newer remote epoch. A read may confirm an
    // earlier disable whose ACK was lost; only explicit reconciliation adopts
    // a newly observed epoch for the purpose of disabling it.
    if state.mode != Mode::RevokePending || state.binding != conn.binding {
        return Ok(status("uncertain", Some(state)));
    }
    let control = CONTROL.generation();
    let allowed = || CONTROL.generation() == control && !BLOCKED.load(Ordering::Acquire);
    let reply = conn.consent(json!({"action":"read"}), allowed).await;
    let observed = match reply {
        Ok(v) => v,
        Err(Failure::Retry | Failure::Paused) => return Ok(status("revoke_pending", Some(state))),
        Err(_) => {
            state.uncertain();
            persist(path, state)?;
            return Ok(status("uncertain", Some(state)));
        }
    };
    match revoke_observation(state, &observed) {
        RevokeObservation::Off => {
            state.confirm_off(observed.consent_epoch);
            persist(path, state)?;
            return Ok(observed_status(state));
        }
        RevokeObservation::Conflict => {
            state.uncertain();
            persist(path, state)?;
            return Ok(status("uncertain", Some(state)));
        }
        RevokeObservation::SameEpoch => (),
    }
    match conn
        .consent(
            json!({"action":"disable","expected_epoch":state.epoch,"purge":false}),
            allowed,
        )
        .await
    {
        Ok(reply)
            if !reply.enabled
                && reply.consent_epoch.is_some()
                && reply.consent_epoch != state.epoch =>
        {
            state.confirm_off(reply.consent_epoch);
            persist(path, state)?;
            Ok(observed_status(state))
        }
        Err(Failure::Retry | Failure::Paused | Failure::Conflict) => {
            Ok(status("revoke_pending", Some(state)))
        }
        _ => {
            state.uncertain();
            persist(path, state)?;
            Ok(status("uncertain", Some(state)))
        }
    }
}

/// Persist a local stop. The marker goes away only once the journal itself
/// records the stop; if it cannot, keep ON out of reach of the next process.
fn persist_stop(path: &std::path::Path, state: &State) -> Result<(), String> {
    if let Err(error) = persist(path, state) {
        let _ = journal::quarantine(path);
        return Err(error);
    }
    journal::clear_stop(path)
}

/// After an app restart: continue the consent given earlier, if the Arena still
/// holds the same epoch for the same credential. Caller holds OPERATION.
async fn resume(
    path: &std::path::Path,
    state: &mut State,
    conn: &Connection,
    control: u64,
) -> Result<SharingStatus, String> {
    let allowed = || CONTROL.unchanged(control) && !BLOCKED.load(Ordering::Acquire);
    let observed = match conn.consent(json!({"action":"read"}), allowed).await {
        Ok(v) => v,
        // Nothing decided; the next cycle asks again.
        Err(_) => return Ok(status("paused", Some(state))),
    };
    if !allowed() {
        return Ok(status("paused", Some(state)));
    }
    let resumed = state.resume(session()?, &observed);
    persist(path, state)?;
    // Losing this race means the user has just stopped sharing.
    if resumed && !CONTROL.enable(control) {
        return Ok(status("paused", Some(state)));
    }
    Ok(observed_status(state))
}

pub(crate) async fn set_sharing(
    server: String,
    worker_id: String,
    enabled: bool,
) -> Result<SharingStatus, String> {
    let path = state_file();
    if !enabled {
        pause();
        // Best effort: the journal written below is the regular record.
        if let Ok(path) = &path {
            let _ = journal::request_stop(path);
        }
    }
    let control = CONTROL.generation();
    let _operation = OPERATION.lock().await;
    let path = path?;
    let saved = load(&path)?;
    if saved.is_none() && journal::has_quarantine(&path) {
        return Ok(SharingStatus {
            state: "uncertain",
            previous_binding_unresolved: true,
        });
    }
    if !enabled {
        let Some(mut state) = saved else {
            // Without a journal this marker is the only record of the choice,
            // and it keeps the default from turning sharing on.
            journal::request_stop(&path)?;
            return Ok(status("off_local", None));
        };
        state.stop_local();
        persist_stop(&path, &state)?;
        if state.mode != Mode::RevokePending {
            return Ok(observed_status(&state));
        }
        if !visible() || BLOCKED.load(Ordering::Acquire) {
            return Ok(status("revoke_pending", Some(&state)));
        }
        let _permit = match crate::credential_use_permit() {
            Ok(p) => p,
            Err(_) => return Ok(status("revoke_pending", Some(&state))),
        };
        let conn = match Connection::new(&server, &worker_id) {
            Ok(c) => c,
            Err(_) => return Ok(status("revoke_pending", Some(&state))),
        };
        if state.binding != conn.binding {
            return Ok(status("binding_changed", Some(&state)));
        }
        return revoke(&path, &mut state, &conn).await;
    }
    enable(&path, saved, &server, &worker_id, control).await
}

/// Caller holds OPERATION and has read CONTROL before taking it.
async fn enable(
    path: &std::path::Path,
    saved: Option<State>,
    server: &str,
    worker_id: &str,
    control: u64,
) -> Result<SharingStatus, String> {
    if BLOCKED.load(Ordering::Acquire) || !visible() || CONTROL.generation() != control {
        return Ok(status("uncertain", saved.as_ref()));
    }
    let _permit = crate::credential_use_permit()?;
    let conn = Connection::new(server, worker_id)?;
    let mut state = saved.unwrap_or_else(|| State::new(conn.binding.clone()));
    if state.binding != conn.binding {
        if state.mode != Mode::Off {
            return Ok(status("binding_changed", Some(&state)));
        }
        let unresolved = state.previous_binding_unresolved;
        state = State::new(conn.binding.clone());
        state.previous_binding_unresolved = unresolved;
    }
    if state.mode != Mode::Off {
        if state.can_report(&conn.binding, session()?) && active(control) {
            return Ok(observed_status(&state));
        }
        if state.mode == Mode::On && CONTROL.fresh() && !journal::stop_requested(path) {
            return resume(path, &mut state, &conn, control).await;
        }
        return Ok(status("uncertain", Some(&state)));
    }
    let allowed = || CONTROL.generation() == control && !BLOCKED.load(Ordering::Acquire);
    let observed = match conn.consent(json!({"action":"read"}), allowed).await {
        Ok(v) => v,
        Err(_) => return Ok(status("off_local", Some(&state))),
    };
    if observed.enabled {
        state.uncertain();
        persist(path, &state)?;
        return Ok(status("uncertain", Some(&state)));
    }
    // An older stop request no longer applies. A stop arriving now has already
    // changed CONTROL, so the check below still sees it.
    journal::clear_stop(path)?;
    if !allowed() {
        return Ok(status("off_local", Some(&state)));
    }
    state.begin_enable(session()?, observed.consent_epoch.clone());
    persist(path, &state)?; // durable session marker BEFORE the enable request
    match conn
        .consent(
            json!({"action":"enable","expected_epoch":observed.consent_epoch}),
            allowed,
        )
        .await
    {
        Ok(reply) if reply.enabled && reply.consent_epoch.is_some() => {
            if state
                .confirm_enable(reply.consent_epoch.unwrap(), session()?)
                .is_err()
            {
                state.uncertain();
                persist(path, &state)?;
                return Ok(status("uncertain", Some(&state)));
            }
            // Commit ON before unblocking the first report, and if opt-out
            // won during the request preserve its now-known epoch for revoke.
            if !allowed() {
                state.stop_local();
                persist(path, &state)?;
                return Ok(observed_status(&state));
            }
            persist(path, &state)?;
            if !CONTROL.enable(control) {
                state.stop_local();
                persist(path, &state)?;
            }
            Ok(observed_status(&state))
        }
        _ => {
            state.uncertain();
            persist(path, &state)?;
            Ok(status("uncertain", Some(&state)))
        }
    }
}

/// Explicit local user action: reconcile *current* binding's remote state
/// while remaining OFF. Never called by automatic polling.
pub(crate) async fn reconcile(server: String, worker_id: String) -> Result<SharingStatus, String> {
    pause();
    let path = state_file()?;
    let _ = journal::request_stop(&path);
    let control = CONTROL.generation();
    let _operation = OPERATION.lock().await;
    if !visible() || !CONTROL.unchanged(control) {
        return Ok(status("uncertain", None));
    }
    let (saved, quarantined) = match journal::read(&path) {
        Ok(value) => (value, false),
        Err(_) => {
            journal::quarantine(&path)?;
            (None, true)
        }
    };
    // Local OFF first, even if credentials are unavailable.
    if let Some(mut state) = saved.clone() {
        state.stop_local();
        persist_stop(&path, &state)?;
    }
    let _permit = crate::credential_use_permit()?;
    let conn = Connection::new(&server, &worker_id)?;
    let mut state = State::new(conn.binding.clone());
    state.previous_binding_unresolved = quarantined
        || journal::has_quarantine(&path)
        || saved.as_ref().is_some_and(|old| {
            old.previous_binding_unresolved
                || (old.binding != conn.binding && old.mode != Mode::Off)
        });
    state.uncertain();
    persist(&path, &state)?;
    BLOCKED.store(false, Ordering::Release);
    let allowed = || CONTROL.generation() == control && !BLOCKED.load(Ordering::Acquire);
    let observed = match conn.consent(json!({"action":"read"}), allowed).await {
        Ok(v) => v,
        Err(_) => return Ok(status("uncertain", Some(&state))),
    };
    if !allowed() {
        return Ok(status("uncertain", Some(&state)));
    }
    if !observed.enabled {
        state.confirm_off(observed.consent_epoch);
        persist(&path, &state)?;
        return Ok(observed_status(&state));
    }
    // Explicit reconciliation is the only path which may select the observed
    // epoch when the local session is uncertain. Still CAS, never blind disable.
    state.mode = Mode::RevokePending;
    state.epoch = observed.consent_epoch;
    persist(&path, &state)?;
    revoke(&path, &mut state, &conn).await
}

fn current_binding(server: &str, worker_id: &str) -> Option<Binding> {
    let _permit = crate::credential_use_permit().ok()?;
    Connection::new(server, worker_id)
        .ok()
        .map(|conn| conn.binding)
}

pub(crate) async fn sync(
    server: String,
    worker_id: String,
    foreground: bool,
) -> Result<SharingStatus, String> {
    VISIBLE.store(foreground, Ordering::Release);
    if !foreground {
        return Ok(status("paused", None));
    }
    let Ok(_operation) = OPERATION.try_lock() else {
        return Ok(status("busy", None));
    };
    let path = state_file()?;
    let Some(mut state) = load(&path)? else {
        // Read before the check, so a stop arriving now is never overtaken.
        let control = CONTROL.generation();
        // On by default once this phone has a credential for the Arena.
        if journal::undecided(&path) && current_binding(&server, &worker_id).is_some() {
            return enable(&path, None, &server, &worker_id, control).await;
        }
        return Ok(if journal::has_quarantine(&path) {
            SharingStatus {
                state: "uncertain",
                previous_binding_unresolved: true,
            }
        } else {
            status("off_local", None)
        });
    };
    if BLOCKED.load(Ordering::Acquire) {
        return Ok(status("uncertain", Some(&state)));
    }
    if state.mode == Mode::Off {
        let same_binding =
            current_binding(&server, &worker_id).is_some_and(|binding| binding == state.binding);
        return Ok(if same_binding {
            observed_status(&state)
        } else {
            status("off_local", Some(&state))
        });
    }
    if state.mode == Mode::On && journal::stop_requested(&path) {
        // The app was closed before it recorded the user's stop. Finish it.
        pause();
        state.stop_local();
        persist_stop(&path, &state)?;
    }
    let control = CONTROL.generation();
    let resumable = state.mode == Mode::On && CONTROL.fresh();
    let reporting = active(control)
        && SESSION
            .get()
            .is_some_and(|id| state.can_report(&state.binding, id));
    if state.mode != Mode::RevokePending && !reporting && !resumable {
        return Ok(status("uncertain", Some(&state)));
    }
    if !visible() {
        return Ok(status("paused", Some(&state)));
    }
    let _permit = match crate::credential_use_permit() {
        Ok(p) => p,
        Err(_) => return Ok(status("paused", Some(&state))),
    };
    let conn = match Connection::new(&server, &worker_id) {
        Ok(c) => c,
        Err(_) => {
            // Right after a start the connection may not be ready yet.
            if !resumable {
                pause();
            }
            return Ok(status("binding_changed", Some(&state)));
        }
    };
    if state.binding != conn.binding {
        pause();
        return Ok(status("binding_changed", Some(&state)));
    }
    if state.mode == Mode::RevokePending {
        return revoke(&path, &mut state, &conn).await;
    }
    if resumable {
        return resume(&path, &mut state, &conn, control).await;
    }
    if !state.can_report(&conn.binding, session()?) || !active(control) {
        return Ok(status("uncertain", Some(&state)));
    }
    match state.expire_pending(system_unix_ms()?) {
        Ok(true) => {
            persist(&path, &state)?;
            return Ok(status("expired", Some(&state)));
        }
        Ok(false) => (),
        Err(_) => {
            pause();
            state.uncertain();
            persist(&path, &state)?;
            return Ok(status("uncertain", Some(&state)));
        }
    }
    if state.pending.is_none() {
        if !state.profile_delivered {
            let profile =
                tauri::async_runtime::spawn_blocking(crate::android_hardware_profile::inspect)
                    .await
                    .map_err(|_| STATE_ERROR)??;
            let mut payload = serde_json::to_value(profile).map_err(|_| STATE_ERROR)?;
            payload
                .as_object_mut()
                .ok_or(STATE_ERROR)?
                .remove("schema_version");
            if state
                .begin_report(Stream::Profile, random_nonce()?, system_unix_ms()?, payload)
                .is_err()
            {
                pause();
                state.uncertain();
                persist(&path, &state)?;
                return Ok(status("uncertain", Some(&state)));
            }
        } else {
            let snapshot = tauri::async_runtime::spawn_blocking(|| {
                crate::android_resource_snapshot::sample_with_activity(
                    true,
                    crate::android_resource_snapshot::activity_now(),
                )
            })
            .await
            .map_err(|_| STATE_ERROR)??;
            let Some(snapshot) = snapshot else {
                return Ok(observed_status(&state));
            };
            let mut payload = serde_json::to_value(snapshot).map_err(|_| STATE_ERROR)?;
            let data = payload.as_object_mut().ok_or(STATE_ERROR)?;
            data.remove("schema_version");
            let id = data
                .remove("sample_id")
                .and_then(|v| v.as_str().map(str::to_owned))
                .ok_or(STATE_ERROR)?;
            if state.resource_delivered.as_deref() == Some(id.as_str()) {
                return Ok(observed_status(&state));
            }
            let observed = data
                .remove("observed_at_ms")
                .and_then(|v| v.as_u64())
                .ok_or(STATE_ERROR)?;
            // The one shared collector may still hold a sample captured
            // before the profile report. Wait for a new observation.
            if observed < state.last_observed_ms && state.resource_delivered.is_none() {
                return Ok(observed_status(&state));
            }
            if state
                .begin_report(Stream::Resources, id, observed, payload)
                .is_err()
            {
                pause();
                state.uncertain();
                persist(&path, &state)?;
                return Ok(status("uncertain", Some(&state)));
            }
        }
        if !active(control) || !visible() {
            return Ok(status("paused", Some(&state)));
        }
        persist(&path, &state)?; // allocation and immutable report before any attempt
    }
    let pending = state.pending.as_ref().ok_or(STATE_ERROR)?;
    match conn.send(pending, control).await {
        Ok(()) if active(control) => {
            state.finish_report();
            persist(&path, &state)?;
            Ok(observed_status(&state))
        }
        Ok(()) | Err(Failure::Paused) => Ok(status("paused", Some(&state))),
        Err(Failure::Retry) => Ok(status("retry", Some(&state))),
        Err(_) => {
            pause();
            state.uncertain();
            persist(&path, &state)?;
            Ok(status("uncertain", Some(&state)))
        }
    }
}
