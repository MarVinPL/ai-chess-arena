//! Fail-closed coordinator idle evidence for Android Worker update checks.
//! An authenticated HTTPS response must echo a per-request OS-random nonce,
//! identify the Worker, report zero tasks and carry a recent server timestamp.
//! This is only a read-only safety check, NOT permission to install.

use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::time::{SystemTime, UNIX_EPOCH};

#[cfg(target_os = "android")]
pub(crate) const PHONE_PROTOCOL_VERSION: u8 = 3;
const MAX_IDLE_AGE_MS: u64 = 30_000;
const MAX_FUTURE_SKEW_MS: u64 = 5_000;

pub(crate) fn random_nonce() -> Result<String, String> {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes)
        .map_err(|_| "Brak bezpiecznego źródła losowości")?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect::<String>())
}

pub(crate) fn system_unix_ms() -> Result<u64, String> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH)
        .map_err(|_| "Nieprawidłowy czas systemowy")?;
    u64::try_from(now.as_millis()).map_err(|_| "Nieprawidłowy czas systemowy".into())
}

pub(crate) fn fresh_authenticated_idle(
    response: &Value,
    worker_id: &str,
    nonce: &str,
    now_ms: u64,
) -> bool {
    if nonce.len() != 32 || !nonce.bytes().all(|c|
        c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return false;
    }
    if response.get("state").and_then(Value::as_str) != Some("idle_confirmed")
        || response.get("authenticated").and_then(Value::as_bool) != Some(true)
        || response.get("source").and_then(Value::as_str) != Some("coordinator")
        || response.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || response.get("nonce").and_then(Value::as_str) != Some(nonce)
        || response.get("active_tasks").and_then(Value::as_u64) != Some(0) {
        return false;
    }
    let Some(checked_at) = response.get("checked_at_unix_ms").and_then(Value::as_u64)
        else { return false; };
    if checked_at > now_ms {
        checked_at - now_ms <= MAX_FUTURE_SKEW_MS
    } else {
        now_ms - checked_at <= MAX_IDLE_AGE_MS
    }
}

/// A coordinator-issued reservation token is a short-lived capability and
/// must never be returned to the webview or included in diagnostic logs.
#[derive(Debug)]
#[allow(dead_code)]
pub(crate) struct UpdateHold {
    pub(crate) token: String,
    pub(crate) expires_at_unix_ms: u64,
}

/// Validate an authenticated reserve response before *ever* passing a hold
/// into the installer. This proves only server confirmation, not that the
/// APK or Android installation is safe.
#[allow(dead_code)]
pub(crate) fn verify_reservation_reply(
    response: &Value,
    worker_id: &str,
    nonce: &str,
    now_ms: u64,
) -> Result<UpdateHold, String> {
    if nonce.len() != 32 || !nonce.bytes().all(|c|
        c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return Err("Nieprawidłowy identyfikator rezerwacji".into());
    }
    if response.get("state").and_then(Value::as_str) != Some("reserved")
        || response.get("authenticated").and_then(Value::as_bool) != Some(true)
        || response.get("source").and_then(Value::as_str) != Some("coordinator")
        || response.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || response.get("nonce").and_then(Value::as_str) != Some(nonce)
        || response.get("install_allowed").and_then(Value::as_bool) != Some(false) {
        return Err("Niepotwierdzona rezerwacja koordynatora".into());
    }
    let token = response.get("hold_token").and_then(Value::as_str)
        .ok_or("Brak tokenu rezerwacji")?;
    if token.len() != 64 || !token.bytes().all(|c|
        c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return Err("Nieprawidłowy token rezerwacji".into());
    }
    let expires_at = response.get("expires_at_unix_ms").and_then(Value::as_u64)
        .ok_or("Brak czasu ważności rezerwacji")?;
    let remaining = expires_at.checked_sub(now_ms)
        .ok_or("Rezerwacja już wygasła")?;
    // Server issues 300-second holds. Reject implausibly distant deadlines
    // instead of trusting arbitrary fields supplied by a stale intermediary.
    if remaining < 5_000 || remaining > 305_000 {
        return Err("Rezerwacja jest nieaktualna lub ma niepoprawny czas ważności".into());
    }
    Ok(UpdateHold { token: token.to_owned(), expires_at_unix_ms: expires_at })
}

/// Releasing a reservation is NOT a new idle confirmation. The coordinator
/// deliberately returns unknown, so new tasks require reconciliation.
#[allow(dead_code)]
pub(crate) fn verify_release_reply(
    response: &Value,
    worker_id: &str,
    nonce: &str,
) -> bool {
    nonce.len() == 32
        && nonce.bytes().all(|c|
            c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        && response.get("released").and_then(Value::as_bool) == Some(true)
        && response.get("authenticated").and_then(Value::as_bool) == Some(true)
        && response.get("source").and_then(Value::as_str) == Some("coordinator")
        && response.get("worker_id").and_then(Value::as_str) == Some(worker_id)
        && response.get("nonce").and_then(Value::as_str) == Some(nonce)
        && response.get("state").and_then(Value::as_str) == Some("unknown")
        && response.get("install_allowed").and_then(Value::as_bool) == Some(false)
}

/// Only trusted native Rust code should call these transport functions.
/// Frontend callers must never receive or persist the reservation capability.
/// Never follow cross-origin/HTTP redirects with the machine credential.
#[allow(dead_code)]
pub(crate) fn coordinator_endpoint(base: &str, action: &str) -> Result<reqwest::Url, String> {
    if !matches!(action, "update-reserve" | "update-release" | "update-hold-status" | "update-pause-poll" | "update-resume-status" | "board-view" | "job-poll" | "job-result" | "ready" | "model-source" | "resource-poll" | "resource-validate" | "resource-models" | "resource-request" | "resource-complete" | "resource-challenge" | "resource-prove" | "native-stop-handoff" | "native-stop-handoff-status" | "native-stop-proof-poll" | "native-stop-report" | "native-stop-recovery" | "journal-init-acquire" | "journal-init-complete" | "update-event" | "resume-authorize" | "resume-checkpoint" | "command-poll" | "command-result" | "push-register" | "sleep-diary" | "limit-poll" | "limit-result") {
        return Err("Nieznana operacja koordynatora".into());
    }
    let url = crate::credential_vault::coordinator_url(base)?;
    url.join(&format!("api/remote-workers/{action}"))
        .map_err(|_| "Nieprawidłowy endpoint koordynatora".into())
}

#[cfg(any(target_os = "android", all(test, unix)))]
pub(crate) fn stop_recovery_origin(base: &str) -> Result<String, String> {
    Ok(coordinator_endpoint(base, "native-stop-recovery")?.origin().ascii_serialization())
}

#[cfg(any(target_os = "android", all(test, unix)))]
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StopRecoveryReply {
    authenticated: bool,
    source: String,
    worker_id: String,
    nonce: String,
    job_id: String,
    request_id: String,
    state: String,
    install_allowed: bool,
    dispatch_allowed: bool,
}
#[cfg(any(target_os = "android", all(test, unix)))]
impl StopRecoveryReply {
    fn matches(&self, worker: &str, nonce: &str, job: &str, request: &str) -> bool {
        self.authenticated && self.source == "coordinator" && self.worker_id == worker
            && self.nonce == nonce && self.job_id == job && self.request_id == request
            && self.state == "stop_recovery_validated" && !self.install_allowed && !self.dispatch_allowed
    }
}
// Active recovery is only a read-only snapshot. A historical receipt is
// separately validated against the exact durable STOP2 report.
#[cfg(any(target_os = "android", all(test, unix)))]
pub(crate) enum StopRecoveryOutcome {
    Active,
    Received(crate::android_native_stop_outbox::VerifiedStopReceipt),
}

#[cfg(any(target_os = "android", all(test, unix)))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum StopTransportError {
    Identity,
    Unavailable,
    Http(u16),
    InvalidReply,
}

#[cfg(any(target_os = "android", all(test, unix)))]
impl StopTransportError {
    fn message(self) -> String {
        match self {
            Self::Identity => "Niezgodna tożsamość raportu STOP",
            Self::Unavailable => "Koordynator STOP niedostępny",
            Self::Http(_) => "Koordynator odrzucił raport lub recovery STOP",
            Self::InvalidReply => "Nieprawidłowa odpowiedź koordynatora STOP",
        }.into()
    }
}

#[cfg(any(target_os = "android", all(test, unix)))]
#[derive(Clone, Copy)]
enum StopRoute { Recovery, Report }

#[cfg(any(target_os = "android", all(test, unix)))]
fn parse_stop_reply(
    route: StopRoute, base: &str, worker: &str, nonce: &str,
    report: &crate::android_native_stop_outbox::StopReport, body: &[u8],
) -> Result<StopRecoveryOutcome, StopTransportError> {
    use crate::android_native_stop_outbox::VerifiedStopReceipt;
    let (job, request, _) = report.recovery_identity(base, worker)
        .map_err(|_| StopTransportError::Identity)?;
    if body.len() > 4096 || nonce.len() != 32
        || !nonce.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err(StopTransportError::InvalidReply);
    }
    // Parse the original bytes, not a Value: typed serde rejects duplicate
    // fields, unknown fields and wrong types without normalizing them away.
    if matches!(route, StopRoute::Recovery) {
        if let Ok(active) = serde_json::from_slice::<StopRecoveryReply>(body) {
            if active.matches(worker, nonce, job, request) {
                return Ok(StopRecoveryOutcome::Active);
            }
        }
    }
    VerifiedStopReceipt::validate(base, worker, nonce, report, body)
        .map(StopRecoveryOutcome::Received)
        .map_err(|_| StopTransportError::InvalidReply)
}

#[cfg(any(target_os = "android", all(test, unix)))]
async fn stop_request_at(
    endpoint: reqwest::Url, client: reqwest::Client, route: StopRoute,
    base: &str, worker: &str, token: &str, nonce: &str,
    report: &crate::android_native_stop_outbox::StopReport,
) -> Result<StopRecoveryOutcome, StopTransportError> {
    let (job, request, lease) = report.recovery_identity(base, worker)
        .map_err(|_| StopTransportError::Identity)?;
    if token.is_empty() { return Err(StopTransportError::Identity); }
    let response = client.post(endpoint)
        .json(&serde_json::json!({"worker_id":worker,"token":token,"nonce":nonce,
            "job_id":job,"request_id":request,"lease_token":lease}))
        .send().await.map_err(|_| StopTransportError::Unavailable)?;
    if response.status() != reqwest::StatusCode::OK {
        return Err(StopTransportError::Http(response.status().as_u16()));
    }
    let body = crate::bounded_response_bytes(response, 4096).await
        .map_err(|error| if error == "Błąd odczytu HTTPS" { StopTransportError::Unavailable } else { StopTransportError::InvalidReply })?;
    parse_stop_reply(route, base, worker, nonce, report, &body)
}

#[cfg(target_os = "android")]
async fn stop_request(
    route: StopRoute, base: &str, worker: &str, token: &str,
    report: &crate::android_native_stop_outbox::StopReport,
) -> Result<StopRecoveryOutcome, StopTransportError> {
    let action = match route { StopRoute::Recovery => "native-stop-recovery", StopRoute::Report => "native-stop-report" };
    let endpoint = coordinator_endpoint(base, action).map_err(|_| StopTransportError::Identity)?;
    let nonce = random_nonce().map_err(|_| StopTransportError::Unavailable)?;
    let client = update_http_client().map_err(|_| StopTransportError::Unavailable)?;
    stop_request_at(endpoint, client, route, base, worker, token, &nonce, report).await
}

#[cfg(target_os = "android")]
pub(crate) async fn recover_native_stop(
    base: &str, worker: &str, token: &str, report: &crate::android_native_stop_outbox::StopReport,
) -> Result<StopRecoveryOutcome, StopTransportError> {
    stop_request(StopRoute::Recovery, base, worker, token, report).await
}

// A retry always starts with read-only recovery, so a report committed
// before a lost response is not submitted again unnecessarily.
#[cfg(any(target_os = "android", all(test, unix)))]
const STOP_RETRY_BACKOFF_MS: [u64; 2] = [1000, 2000];

#[cfg(any(target_os = "android", all(test, unix)))]
impl StopTransportError {
    fn retryable(self) -> bool {
        matches!(self, Self::Unavailable | Self::Http(429 | 500..=599))
    }
}

#[cfg(any(target_os = "android", all(test, unix)))]
async fn receipt_with_retry<F, Fut, D, Delay>(
    mut request: F, mut delay: D,
) -> Result<crate::android_native_stop_outbox::VerifiedStopReceipt, StopTransportError>
where
    F: FnMut(StopRoute) -> Fut,
    Fut: std::future::Future<Output = Result<StopRecoveryOutcome, StopTransportError>>,
    D: FnMut(u64) -> Delay,
    Delay: std::future::Future<Output = ()>,
{
    for attempt in 0..=STOP_RETRY_BACKOFF_MS.len() {
        let result = match request(StopRoute::Recovery).await {
            Ok(StopRecoveryOutcome::Received(receipt)) => return Ok(receipt),
            Ok(StopRecoveryOutcome::Active) => match request(StopRoute::Report).await {
                Ok(StopRecoveryOutcome::Received(receipt)) => return Ok(receipt),
                Ok(StopRecoveryOutcome::Active) => StopTransportError::InvalidReply,
                Err(error) => error,
            },
            Err(error) => error,
        };
        if !result.retryable() || attempt == STOP_RETRY_BACKOFF_MS.len() {
            return Err(result);
        }
        delay(STOP_RETRY_BACKOFF_MS[attempt]).await;
    }
    unreachable!("bounded retry loop")
}

#[cfg(target_os = "android")]
pub(crate) async fn receive_stop_with_retry(
    base: &str, worker: &str, token: &str, report: &crate::android_native_stop_outbox::StopReport,
) -> Result<crate::android_native_stop_outbox::VerifiedStopReceipt, StopTransportError> {
    receipt_with_retry(
        |route| stop_request(route, base, worker, token, report),
        |ms| tokio::time::sleep(std::time::Duration::from_millis(ms)),
    ).await
}

// Read-only callers remain blocked while a STOP report is pending.
#[cfg(target_os = "android")]
pub(crate) async fn validate_pending_stop(
    base: &str, worker: &str, token: &str, report: &crate::android_native_stop_outbox::StopReport,
) -> Result<(), String> {
    recover_native_stop(base, worker, token, report).await
        .map(|_| ()).map_err(StopTransportError::message)
}
#[cfg(any(target_os = "android", all(test, unix)))]
pub(crate) async fn pending_stop_dispatch_gate<F: std::future::Future<Output = Result<(), String>>>(
    report: Option<crate::android_native_stop_outbox::StopReport>,
    validate: impl FnOnce(crate::android_native_stop_outbox::StopReport) -> F,
) -> Result<(), String> {
    match report {
        None => Ok(()),
        Some(report) => {
            validate(report).await?;
            Err("Raport STOP oczekuje na dostarczenie i uzgodnienie".into())
        }
    }
}
#[allow(dead_code)]
pub(crate) fn valid_worker_id(worker_id: &str) -> bool {
    (8..=96).contains(&worker_id.len()) && worker_id.bytes().all(|c|
        c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
}

#[allow(dead_code)]
pub(crate) fn update_http_client() -> Result<reqwest::Client, String> {
    crate::tls::client_builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(12))
        .build().map_err(|_| "Nie można utworzyć klienta HTTPS".into())
}

/// Native proof that this coordinator fenced this Worker for this token.
#[allow(dead_code)]
pub(crate) struct JournalInitAuthorization {
    server: reqwest::Url,
    worker_id: String,
    token_digest: [u8; 32],
    nonce: String,
    checked_at_unix_ms: u64,
    baseline_version: Option<u64>,
}

#[allow(dead_code)]
impl JournalInitAuthorization {
    pub(crate) fn matches(
        &self, base: &str, worker_id: &str, machine_token: &str, now_ms: u64,
    ) -> bool {
        let token_digest: [u8; 32] = Sha256::digest(machine_token.as_bytes()).into();
        coordinator_endpoint(base, "journal-init-acquire").as_ref() == Ok(&self.server)
            && self.worker_id == worker_id
            && self.token_digest == token_digest
            && journal_init_time_current(self.checked_at_unix_ms, now_ms)
    }

    pub(crate) fn baseline_version(&self) -> Option<u64> {
        self.baseline_version
    }

    pub(crate) fn nonce(&self) -> &str {
        &self.nonce
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct JournalInitReply {
    contract_version: u64,
    authenticated: bool,
    source: String,
    worker_id: String,
    nonce: String,
    fenced: bool,
    checked_at_unix_ms: u64,
    install_allowed: bool,
    #[serde(default)]
    baseline_version: Option<u64>,
}

fn journal_init_time_current(checked_at: u64, now_ms: u64) -> bool {
    now_ms.saturating_sub(checked_at) <= MAX_IDLE_AGE_MS
        && checked_at.saturating_sub(now_ms) <= MAX_FUTURE_SKEW_MS
}

impl JournalInitReply {
    fn verify(
        self, server: reqwest::Url, worker_id: &str, machine_token: &str,
        nonce: String, started_ms: u64, now_ms: u64, baseline_version: Option<u64>,
    ) -> Result<JournalInitAuthorization, String> {
        if self.baseline_version != baseline_version || self.contract_version != 1 || !self.authenticated || self.source != "coordinator"
            || self.worker_id != worker_id || self.nonce != nonce
            || !self.fenced || self.install_allowed || now_ms < started_ms
            || self.checked_at_unix_ms < started_ms.saturating_sub(MAX_FUTURE_SKEW_MS)
            || !journal_init_time_current(self.checked_at_unix_ms, now_ms)
        {
            return Err("Koordynator nie potwierdził blokady inicjalizacji".into());
        }
        Ok(JournalInitAuthorization {
            server,
            worker_id: self.worker_id,
            token_digest: Sha256::digest(machine_token.as_bytes()).into(),
            nonce,
            checked_at_unix_ms: self.checked_at_unix_ms,
            baseline_version: self.baseline_version,
        })
    }
}

#[allow(dead_code)]
pub(crate) async fn acquire_journal_init(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<JournalInitAuthorization, String> {
    request_journal_init(base, worker_id, machine_token, random_nonce()?, false, None).await
}

pub(crate) async fn request_journal_init(
    base: &str, worker_id: &str, machine_token: &str, nonce: String, retry: bool, baseline_version: Option<u64>,
) -> Result<JournalInitAuthorization, String> {
    if !valid_worker_id(worker_id)
        || !(24..=512).contains(&machine_token.len())
        || !machine_token.is_ascii()
    {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let endpoint = coordinator_endpoint(base, "journal-init-acquire")?;
    let started_ms = system_unix_ms()?;
    let mut payload = serde_json::json!({
        "worker_id": worker_id, "token": machine_token, "nonce": nonce
    });
    if retry {
        payload["retry"] = Value::Bool(true);
    }
    if let Some(version) = baseline_version {
        payload["baseline_version"] = version.into();
    }
    let response = update_http_client()?.post(endpoint.clone())
        .json(&payload)
        .send().await.map_err(|_| "Brak odpowiedzi koordynatora inicjalizacji")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Koordynator odmówił blokady inicjalizacji".into());
    }
    let reply: JournalInitReply = crate::bounded_json_response(response, 4096).await?;
    reply.verify(endpoint, worker_id, machine_token, nonce, started_ms, system_unix_ms()?, baseline_version)
}

#[cfg(target_os = "android")]
#[allow(dead_code)]
pub(crate) async fn complete_journal_init(
    base: &str, worker_id: &str,
) -> Result<(), String> {
    let endpoint = coordinator_endpoint(base, "journal-init-complete")?;
    let token = crate::token_entry()?.get_password(base, worker_id)?;
    // This call holds the credential and journal gates only for local I/O.
    let completion = crate::credential_journal::completion(base, worker_id, &token)?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": completion.worker_id, "token": token, "nonce": completion.nonce,
            "pair_marker": completion.pair_marker, "origin": completion.origin,
        }))
        .send().await.map_err(|_| "Brak potwierdzenia koordynatora inicjalizacji")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Koordynator odmówił zatwierdzenia inicjalizacji".into());
    }
    let reply: Value = crate::bounded_json_response(response, 4096).await?;
    if reply != serde_json::json!({
        "contract_version": 1, "authenticated": true, "source": "coordinator",
        "worker_id": worker_id, "nonce": completion.nonce, "completed": true,
        "state": "unknown", "install_allowed": false,
    }) {
        return Err("Nieprawidłowe potwierdzenie inicjalizacji".into());
    }
    Ok(())
}

#[cfg(any(target_os = "android", test))]
struct JournalReconciliation;

#[cfg(any(target_os = "android", test))]
static RECONCILING_JOURNALS: std::sync::atomic::AtomicBool =
    std::sync::atomic::AtomicBool::new(false);

#[cfg(any(target_os = "android", test))]
impl JournalReconciliation {
    fn start() -> Result<Self, String> {
        use std::sync::atomic::Ordering;
        RECONCILING_JOURNALS.compare_exchange(false, true, Ordering::Acquire, Ordering::Relaxed)
            .map(|_| Self).map_err(|_| "Trwa już uzgadnianie dzienników".into())
    }
}

#[cfg(any(target_os = "android", test))]
impl Drop for JournalReconciliation {
    fn drop(&mut self) {
        RECONCILING_JOURNALS.store(false, std::sync::atomic::Ordering::Release);
    }
}

/// Restart-safe driver for a native package observation and a coordinator
/// baseline approval. The WebView supplies only the connection identity.
#[cfg(target_os = "android")]
#[allow(dead_code)]
pub(crate) async fn reconcile_journal_initialization(
    base: &str, worker_id: &str,
    expectation: &crate::credential_journal::JournalBaseline,
) -> Result<(), String> {
    let _permit = crate::android_local_llama::acquire_local_operation()?;
    let _credential_use = crate::credential_use_permit()?;
    let _operation = JournalReconciliation::start()?;
    coordinator_endpoint(base, "journal-init-acquire")?;
    if !valid_worker_id(worker_id) { return Err("Nieprawidłowy identyfikator Workera".into()); }
    let (token, nonce, committed) =
        crate::credential_journal::prepare_reconciliation(base, worker_id, expectation)
            .map_err(|e| format!("przygotowanie w telefonie: {e}"))?;
    if !committed {
        let authorization = request_journal_init(base, worker_id, &token, nonce, true, Some(expectation.version())).await
            .map_err(|e| format!("zgoda serwera: {e}"))?;
        crate::credential_journal::initialize_authorized_pair(base, worker_id, &authorization, expectation)
            .map_err(|e| format!("zapis w telefonie: {e}"))?;
    }
    complete_journal_init(base, worker_id).await.map_err(|e| format!("potwierdzenie serwera: {e}"))?;
    crate::credential_journal::finish_reconciliation(base, worker_id, &token)
        .map_err(|e| format!("zakończenie w telefonie: {e}"))
}

/// Authenticated, atomic coordinator reservation. A future installer must
/// acquire this only after it has verified APK bytes AND OS signing identity.
/// This API is internal; it is intentionally not a Tauri webview command.
#[allow(dead_code)]
#[cfg(target_os = "android")]
pub(crate) async fn reserve_update(
    base: &str, worker_id: &str, machine_token: &str,
    intent: &crate::android_update_recovery::SessionIntent,
) -> Result<UpdateHold, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let endpoint = coordinator_endpoint(base, "update-reserve")?;
    let mut secret = [0u8; 32];
    getrandom::fill(&mut secret)
        .map_err(|_| "Brak losowego tokenu rezerwacji")?;
    let hold_token: String = secret.iter().map(|b| format!("{b:02x}")).collect();
    let pending = crate::android_update_recovery::PendingHold {
        server: base.to_owned(), worker_id: worker_id.to_owned(), hold_token,
        interrupted: None, session_intent: Some(intent.clone()),
    };
    // The journal MUST be recoverable before the coordinator sees the request.
    {
        let _credential_guard = crate::credential_change_gate()?;
        if crate::token_entry()?.get_password(base, worker_id)? != machine_token
            || crate::token_entry()?.bound_password(base, worker_id)?.1 != intent.credential_generation {
            return Err("Token Workera zmienił się".into());
        }
        if crate::android_update_install_journal::load()?.is_some() {
            return Err("Nierozliczona instalacja".into());
        }
        crate::android_update_recovery::save_pending(&pending)?;
    }
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce,
            "hold_token": pending.hold_token
        }))
        .send().await.map_err(|_| "Brak potwierdzenia rezerwacji")?;
    if !response.status().is_success() {
        return Err("Koordynator odmówił rezerwacji aktualizacji".into());
    }
    let body: Value = crate::bounded_json_response(response, 4096).await.map_err(|_|
        "Nieprawidłowa odpowiedź koordynatora")?;
    let verified = verify_reservation_reply(&body, worker_id, &nonce, system_unix_ms()?)?;
    if verified.token != pending.hold_token {
        return Err("Koordynator nie potwierdził zapisanego tokenu rezerwacji".into());
    }
    Ok(verified)
}

// Source integration only; B3 and explicit approval are required before
// enabling this path. No new IPC command or background operation.
#[cfg(target_os = "android")]
pub(crate) const INTERRUPTED_UPDATE_ENABLED: bool = false;

#[cfg(any(target_os = "android", test))]
mod interrupted_update {
    use super::*;
    use crate::android_update_recovery::{InterruptedStopIdentity, PendingHold};
    #[cfg(target_os = "android")]
    use crate::android_update_recovery::InterruptedUpdate;
    use std::time::{Duration, Instant};

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Offer {
        authenticated: bool,
        source: String,
        nonce: String,
        worker_id: String,
        origin: String,
        state: String,
        stop: InterruptedStopIdentity,
        install_allowed: bool,
        resume_available: bool,
    }

    fn verify_offer(
        body: Value, worker_id: &str, origin: &str, nonce: &str,
    ) -> Result<InterruptedStopIdentity, String> {
        let reply: Offer = serde_json::from_value(body)
            .map_err(|_| "Nieprawidłowy dowód STOP")?;
        if nonce.len() != 32 || !nonce.bytes().all(|c|
                c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            || !reply.authenticated || reply.source != "coordinator"
            || reply.worker_id != worker_id || reply.origin != origin || reply.nonce != nonce
            || reply.state != "stop_verified" || !reply.stop.valid()
            || reply.install_allowed || reply.resume_available
        {
            return Err("Niepotwierdzony STOP dla aktualizacji".into());
        }
        Ok(reply.stop)
    }

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Receipt {
        worker_id: String,
        job_id: String,
        request_id: String,
        lease_sha256: String,
        checkpoint_sha256: String,
        release_operation_id: String,
        hold_sha256: String,
        origin: String,
        created_at_unix_ms: u64,
        expires_at_unix_ms: u64,
        state: String,
        install_allowed: bool,
        resume_available: bool,
    }

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Reply {
        authenticated: bool,
        source: String,
        nonce: String,
        receipt: Receipt,
    }

    /// Non-secret proof of one exact, still active B1 receipt, never install
    /// authorization by itself. Retain the first monotonic deadline on recheck.
    pub(crate) struct VerifiedInterruptedHold {
        binding: String,
        created_at: u64,
        expires_at: u64,
        deadline: Instant,
    }

    impl VerifiedInterruptedHold {
        pub(crate) fn same_receipt(&self, other: &Self) -> bool {
            self.binding == other.binding && self.created_at == other.created_at
                && self.expires_at == other.expires_at
        }

        fn valid_at(&self, pending: &PendingHold, now: u64, mono: Instant) -> Result<(), String> {
            if pending.interrupted_binding()?.as_deref() != Some(self.binding.as_str())
                || self.created_at > now.saturating_add(5_000)
                || self.expires_at.checked_sub(now).unwrap_or(0) < 5_000
                || self.deadline.checked_duration_since(mono).unwrap_or_default()
                    < Duration::from_secs(5)
            {
                return Err("Dowód rezerwacji aktualizacji wygasł lub zmienił się".into());
            }
            Ok(())
        }

        #[cfg(target_os = "android")]
        pub(crate) fn require_current(&self, pending: &PendingHold) -> Result<(), String> {
            self.valid_at(pending, system_unix_ms()?, Instant::now())
        }
    }

    fn verify_receipt(
        body: Value, pending: &PendingHold, nonce: &str, now: u64, started: Instant,
    ) -> Result<VerifiedInterruptedHold, String> {
        let op = pending.interrupted.as_ref().ok_or("Brak powiązania operacji")?;
        let origin = crate::credential_vault::coordinator_url(&pending.server)?
            .origin().ascii_serialization();
        let reply: Reply = serde_json::from_value(body)
            .map_err(|_| "Nieprawidłowe potwierdzenie przerwanej aktualizacji")?;
        let r = reply.receipt;
        let hold_sha = crate::hexfmt::hex(Sha256::digest(pending.hold_token.as_bytes()));
        if nonce.len() != 32 || !nonce.bytes().all(|c|
                c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            || !reply.authenticated || reply.source != "coordinator" || reply.nonce != nonce
            || r.worker_id != pending.worker_id || r.origin != origin
            || r.job_id != op.stop.job_id || r.request_id != op.stop.request_id
            || r.lease_sha256 != op.stop.lease_sha256 || r.checkpoint_sha256 != op.stop.checkpoint_sha256
            || r.release_operation_id != op.release_operation_id || r.hold_sha256 != hold_sha
            || r.state != "reserved" || r.install_allowed || r.resume_available
            || !matches!(r.expires_at_unix_ms.checked_sub(r.created_at_unix_ms), Some(299_999..=300_001))
            || r.created_at_unix_ms > now.saturating_add(5_000)
        {
            return Err("Rezerwacja dotyczy innej operacji lub nie jest aktywna".into());
        }
        let remaining = r.expires_at_unix_ms.checked_sub(now)
            .filter(|n| (5_000..=305_000).contains(n))
            .ok_or("Rezerwacja wygasła")?;
        let proof = VerifiedInterruptedHold {
            binding: pending.interrupted_binding()?.ok_or("Brak powiązania hold")?,
            created_at: r.created_at_unix_ms, expires_at: r.expires_at_unix_ms,
            // Use the request start, not a later response, conservatively.
            deadline: started.checked_add(Duration::from_millis(remaining))
                .ok_or("Nieprawidłowy termin rezerwacji")?,
        };
        proof.valid_at(pending, now, Instant::now())?;
        Ok(proof)
    }

    /// Caller holds local operation, exclusive GGUF and credential-use permits
    /// throughout. Only the exact saved operation may reach B1.
    #[cfg(target_os = "android")]
    async fn request_receipt(
        pending: &PendingHold, mut check_only: bool,
    ) -> Result<VerifiedInterruptedHold, String> {
        if !INTERRUPTED_UPDATE_ENABLED {
            return Err("Aktualizacja przerwanego zadania nie jest jeszcze włączona".into());
        }
        let op = pending.interrupted.as_ref().ok_or("Brak powiązania operacji")?;
        let endpoint = coordinator_endpoint(&pending.server, "update-reserve")?;
        let origin = endpoint.origin().ascii_serialization();
        for _ in 0..2 {
            if crate::android_update_recovery::load_pending()?.as_ref() != Some(pending) {
                return Err("Zapisana rezerwacja zmieniła się".into());
            }
            let (token, generation) = crate::token_entry()?
                .bound_password(&pending.server, &pending.worker_id)?;
            if generation != op.credential_generation {
                return Err("Zapisane poświadczenie zmieniło się".into());
            }
            let nonce = random_nonce()?;
            let started = Instant::now();
            let response = update_http_client()?.post(endpoint.clone()).json(&serde_json::json!({
                "mode": if check_only { "interrupted-check" } else { "interrupted-reserve" },
                "worker_id": pending.worker_id, "token": token, "nonce": nonce, "origin": origin,
                "job_id": op.stop.job_id, "request_id": op.stop.request_id,
                "lease_sha256": op.stop.lease_sha256, "checkpoint_sha256": op.stop.checkpoint_sha256,
                "release_operation_id": op.release_operation_id, "hold_token": pending.hold_token,
            })).send().await;
            let response = match response {
                Ok(response) => response,
                Err(_) if !check_only => {
                    // Unknown response: read the exact receipt, never create
                    // another reservation or extend the original deadline.
                    check_only = true;
                    continue;
                }
                Err(_) => return Err("Brak odpowiedzi dla zapisanej rezerwacji".into()),
            };
            if response.status() != reqwest::StatusCode::OK {
                return Err("Koordynator odmówił potwierdzenia przerwanej aktualizacji".into());
            }
            let body = crate::bounded_json_response(response, 4096).await?;
            return verify_receipt(body, pending, &nonce, system_unix_ms()?, started);
        }
        Err("Nierozliczona rezerwacja przerwanej aktualizacji".into())
    }

    #[cfg(target_os = "android")]
    pub(crate) async fn reserve(
        base: &str, worker_id: &str, release_operation_id: &str, apk_sha256: &str,
        previous: u64, target: u64,
        intent: &crate::android_update_recovery::SessionIntent,
    ) -> Result<(PendingHold, VerifiedInterruptedHold), String> {
        if !INTERRUPTED_UPDATE_ENABLED || !valid_worker_id(worker_id) {
            return Err("Aktualizacja przerwanego zadania nie jest jeszcze dostępna".into());
        }
        let server = crate::credential_vault::coordinator_url(base)?.to_string();
        let endpoint = coordinator_endpoint(&server, "update-resume-status")?;
        let origin = endpoint.origin().ascii_serialization();
        let (token, generation) = crate::token_entry()?.bound_password(&server, worker_id)?;
        let nonce = random_nonce()?;
        let response = update_http_client()?.post(endpoint).json(&serde_json::json!({
            "mode": "interrupted-offer", "worker_id": worker_id, "token": token,
            "nonce": nonce, "origin": origin,
        })).send().await.map_err(|_| "Brak odpowiedzi dla STOP")?;
        if response.status() != reqwest::StatusCode::OK {
            return Err("Koordynator nie potwierdził STOP".into());
        }
        let stop = verify_offer(crate::bounded_json_response(response, 4096).await?,
                                worker_id, &origin, &nonce)?;
        let mut secret = [0u8; 32];
        getrandom::fill(&mut secret).map_err(|_| "Brak losowego tokenu rezerwacji")?;
        let pending = PendingHold {
            server, worker_id: worker_id.to_owned(),
            hold_token: secret.iter().map(|b| format!("{b:02x}")).collect(),
            interrupted: Some(InterruptedUpdate {
                schema_version: 1, stop, credential_generation: generation.clone(),
                release_operation_id: release_operation_id.to_owned(), apk_sha256: apk_sha256.to_owned(),
                previous_version_code: previous, target_version_code: target,
            }), session_intent: Some(intent.clone()),
        };
        {
            let _guard = crate::credential_change_gate()?;
            if crate::token_entry()?.bound_password(&pending.server, worker_id)? != (token, generation)
                || crate::android_update_install_journal::load()?.is_some()
            {
                return Err("Poświadczenie lub stan instalacji zmienił się".into());
            }
            // Existing encrypted slot; do not overwrite or create a second hold.
            crate::android_update_recovery::save_pending(&pending)?;
        }
        let receipt = request_receipt(&pending, false).await?;
        Ok((pending, receipt))
    }

    #[cfg(target_os = "android")]
    pub(crate) async fn recheck(pending: &PendingHold) -> Result<VerifiedInterruptedHold, String> {
        request_receipt(pending, true).await
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use crate::android_update_recovery::InterruptedUpdate;
        use serde_json::json;

        fn pending() -> PendingHold {
            PendingHold {
                server: "https://arena.example/".into(), worker_id: "worker_12345678".into(),
                hold_token: "a".repeat(64), interrupted: Some(InterruptedUpdate {
                    schema_version: 1, stop: InterruptedStopIdentity {
                        job_id: "job_12345678".into(), request_id: "1".repeat(32),
                        lease_sha256: "2".repeat(64), checkpoint_sha256: "3".repeat(64),
                    },
                    credential_generation: "4".repeat(32), release_operation_id: "5".repeat(64),
                    apk_sha256: "6".repeat(64), previous_version_code: 1000, target_version_code: 1001,
                }), session_intent: None,
            }
        }

        fn reply(p: &PendingHold) -> Value {
            let op = p.interrupted.as_ref().unwrap();
            json!({"authenticated":true,"source":"coordinator","nonce":"00112233445566778899aabbccddeeff",
                "receipt":{"worker_id":p.worker_id,"origin":"https://arena.example",
                    "job_id":op.stop.job_id,"request_id":op.stop.request_id,
                    "lease_sha256":op.stop.lease_sha256,"checkpoint_sha256":op.stop.checkpoint_sha256,
                    "release_operation_id":op.release_operation_id,
                    "hold_sha256":crate::hexfmt::hex(Sha256::digest(p.hold_token.as_bytes())),
                    "created_at_unix_ms":100_000,"expires_at_unix_ms":400_000,
                    "state":"reserved","install_allowed":false,"resume_available":false}})
        }

        #[test]
        fn interrupted_receipt_rejects_all_identity_and_state_changes() {
            let p = pending();
            let body = reply(&p);
            let parse = |v| verify_receipt(v, &p, "00112233445566778899aabbccddeeff", 101_000, Instant::now());
            let proof = parse(body.clone()).unwrap();
            assert!(proof.same_receipt(&parse(body.clone()).unwrap()));
            for (field, value) in [
                ("worker_id",json!("worker_other")),("origin",json!("https://other.example")),
                ("job_id",json!("job_other")),("request_id",json!("0".repeat(32))),
                ("lease_sha256",json!("0".repeat(64))),("checkpoint_sha256",json!("0".repeat(64))),
                ("release_operation_id",json!("0".repeat(64))),("hold_sha256",json!("0".repeat(64))),
                ("state",json!("released")),("install_allowed",json!(true)),
                ("resume_available",json!(true)),("expires_at_unix_ms",json!(500_000)),
                ("extra",json!(true)),
            ] {
                let mut bad = body.clone(); bad["receipt"][field] = value;
                assert!(parse(bad).is_err(), "{field}");
            }
            let mut bad = body.clone(); bad["nonce"] = json!("wrong");
            assert!(parse(bad).is_err());
            assert!(proof.valid_at(&p, 400_000, Instant::now()).is_err());
            assert!(proof.valid_at(&p, 101_000, Instant::now()+Duration::from_secs(301)).is_err());
            let mut changed = p.clone(); changed.interrupted.as_mut().unwrap().apk_sha256 = "7".repeat(64);
            assert!(proof.valid_at(&changed, 101_000, Instant::now()).is_err());
        }

        #[test]
        fn interrupted_offer_is_not_install_authorization() {
            let p = pending();
            let mut body = json!({"authenticated":true,"source":"coordinator","nonce":"00112233445566778899aabbccddeeff",
                "worker_id":p.worker_id,"origin":"https://arena.example","state":"stop_verified",
                "stop":p.interrupted.unwrap().stop,"install_allowed":false,"resume_available":false});
            assert!(verify_offer(body.clone(), "worker_12345678", "https://arena.example", "00112233445566778899aabbccddeeff").is_ok());
            body["install_allowed"] = json!(true);
            assert!(verify_offer(body, "worker_12345678", "https://arena.example", "00112233445566778899aabbccddeeff").is_err());
        }
    }
}

#[cfg(target_os = "android")]
pub(crate) use interrupted_update::{reserve as reserve_interrupted_update,
    recheck as recheck_interrupted_update};

/// Read-only recovery of an uncertain coordinator hold after app restart.
/// Uses the secret in the native keyring; never exposes the capability to JS.
/// Even "absent" is only server evidence, NOT proof the Android installer
/// finished, so it must not trigger automatic release or a new assignment.
pub(crate) async fn inspect_pending_update() -> Result<&'static str, String> {
    let pending = crate::android_update_recovery::load_pending()?
        .ok_or("Brak oczekującej rezerwacji".to_string())?;
    if !valid_worker_id(&pending.worker_id) {
        return Err("Nieprawidłowa tożsamość rezerwacji".into());
    }
    let machine_token = crate::token_entry()?.get_password(&pending.server, &pending.worker_id)?;
    let endpoint = coordinator_endpoint(&pending.server, "update-hold-status")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": pending.worker_id, "token": machine_token,
            "nonce": nonce, "hold_token": pending.hold_token
        }))
        .send().await.map_err(|_| "Nie udało się uzgodnić rezerwacji")?;
    if !response.status().is_success() {
        return Err("Koordynator nie potwierdził stanu rezerwacji".into());
    }
    let body: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|_| "Nieprawidłowa odpowiedź koordynatora".to_string())?;
    if body.get("authenticated").and_then(Value::as_bool) != Some(true)
        || body.get("source").and_then(Value::as_str) != Some("coordinator")
        || body.get("worker_id").and_then(Value::as_str) != Some(pending.worker_id.as_str())
        || body.get("nonce").and_then(Value::as_str) != Some(nonce.as_str())
        || body.get("install_allowed").and_then(Value::as_bool) != Some(false) {
        return Err("Niepotwierdzony status rezerwacji".into());
    }
    match body.get("state").and_then(Value::as_str) {
        Some("active") => Ok("active"),
        Some("expired") => Ok("expired"),
        Some("absent") => Ok("absent"),
        _ => Err("Nieznany stan rezerwacji".into()),
    }
}

#[cfg(target_os = "android")]
pub(crate) struct VerifiedUpdateRelease(crate::android_update_recovery::PendingHold);

#[cfg(target_os = "android")]
impl VerifiedUpdateRelease {
    pub(crate) fn hold(&self) -> &crate::android_update_recovery::PendingHold { &self.0 }
}

#[cfg(any(target_os = "android", test))]
fn release_matches_hold(response: &Value, hold_token: &str) -> bool {
    let digest = crate::hexfmt::hex(Sha256::digest(hold_token.as_bytes()));
    response.get("hold_sha256").and_then(Value::as_str) == Some(digest.as_str())
        && response.get("released_at_unix_ms").and_then(Value::as_u64)
            .is_some_and(|time| time > 0)
}

/// Explicit hold release after a cancelled/completed update transaction.
/// Release does not mark the Worker idle; coordinator sets state=unknown.
/// If release fails, durable coordinator hold stays in force (fail closed).
#[allow(dead_code)]
#[cfg(target_os = "android")]
pub(crate) async fn release_update(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<VerifiedUpdateRelease, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Nieprawidłowe dane zwolnienia rezerwacji".into());
    }
    let pending = crate::android_update_recovery::load_pending()?
        .ok_or("Brak rezerwacji do uzgodnienia")?;
    if pending.server != base || pending.worker_id != worker_id {
        return Err("Rezerwacja dotyczy innego Workera lub koordynatora".into());
    }
    let endpoint = coordinator_endpoint(base, "update-release")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token,
            "nonce": nonce, "hold_token": pending.hold_token
        }))
        .send().await.map_err(|_| "Brak potwierdzenia zwolnienia rezerwacji")?;
    if !response.status().is_success() {
        return Err("Koordynator odmówił zwolnienia rezerwacji".into());
    }
    let body: Value = crate::bounded_json_response(response, 4096).await.map_err(|_|
        "Nieprawidłowa odpowiedź o zwolnieniu rezerwacji")?;
    if verify_release_reply(&body, worker_id, &nonce) && release_matches_hold(&body, &pending.hold_token) {
        Ok(VerifiedUpdateRelease(pending))
    } else {
        Err("Koordynator nie potwierdził zwolnienia rezerwacji".into())
    }
}

/// A stop instruction is NOT proof of actual execution suspension.
/// No webview command or automatic install is attached to this poll.
#[derive(Debug, PartialEq, Eq)]
#[allow(dead_code)]
pub(crate) enum StopInstruction {
    None,
    StopCheckpoint { job_id: String, request_id: String },
    NativeStopCheckpoint { job_id: String, request_id: String, lease_token_sha256: String },
    AwaitReconciliation,
    Blocked,
}

#[allow(dead_code)]
pub(crate) fn verify_pause_poll_reply(
    response: &Value, worker_id: &str, nonce: &str,
) -> Result<StopInstruction, String> {
    if nonce.len() != 32 || !nonce.bytes().all(|b|
        b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || response.get("authenticated").and_then(Value::as_bool) != Some(true)
        || response.get("source").and_then(Value::as_str) != Some("coordinator")
        || response.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || response.get("nonce").and_then(Value::as_str) != Some(nonce)
        || response.get("install_allowed").and_then(Value::as_bool) != Some(false) {
        return Err("Niewiarygodne polecenie wstrzymania Workera".into());
    }
    let instruction = response.get("instruction")
        .and_then(Value::as_object)
        .ok_or("Brak polecenia koordynatora")?;
    match instruction.get("action").and_then(Value::as_str) {
        Some("none") if instruction.len() == 1 => Ok(StopInstruction::None),
        Some("await_reconciliation") if instruction.len() == 1 =>
            Ok(StopInstruction::AwaitReconciliation),
        Some("blocked") if instruction.len() == 1 => Ok(StopInstruction::Blocked),
        Some("stop_checkpoint") if matches!(instruction.len(), 3 | 4) => {
            let job_id = instruction.get("job_id")
                .and_then(Value::as_str).ok_or("Brak zadania do przerwania")?;
            let request_id = instruction.get("request_id")
                .and_then(Value::as_str).ok_or("Brak identyfikatora pauzy")?;
            if !valid_worker_id(job_id) || request_id.len() != 32
                || !request_id.bytes().all(|b|
                    b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
                return Err("Nieprawidłowe polecenie pauzy".into());
            }
            if instruction.len() == 4 {
                let digest = instruction.get("lease_token_sha256").and_then(Value::as_str)
                    .filter(|s| crate::android_model_cache::valid_digest(s))
                    .ok_or("Nieprawidłowy skrót dzierżawy STOP")?;
                return Ok(StopInstruction::NativeStopCheckpoint {
                    job_id: job_id.to_owned(), request_id: request_id.to_owned(),
                    lease_token_sha256: digest.to_owned(),
                });
            }
            Ok(StopInstruction::StopCheckpoint {
                job_id: job_id.to_owned(), request_id: request_id.to_owned(),
            })
        }
        _ => Err("Nieznane polecenie zatrzymania Workera".into()),
    }
}

/// Announce a locally active model to Arena without claiming any active job.
/// The response is bound to this Worker's token and a fresh nonce.
#[allow(dead_code)]
pub(crate) async fn announce_phone_ready(
    base: &str, worker_id: &str, machine_token: &str, model_sha256: &str,
    protocol_version: u8, engine_id: Option<&str>,
) -> Result<&'static str, String> {
    // #869: protocol 5 always names its engine; 3 and 4 never do.
    let engine_ok = match (protocol_version, engine_id) {
        (3 | 4, None) => true,
        (5, Some("llama.cpp" | "nord")) => true,
        _ => false,
    };
    if !valid_worker_id(worker_id) || machine_token.is_empty() || !engine_ok
        || model_sha256.len() != 64 || !model_sha256.bytes().all(|b|
            b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err("Nieprawidłowa gotowość lokalnego modelu".into());
    }
    let endpoint = coordinator_endpoint(base, "ready")?;
    let nonce = random_nonce()?;
    let mut body = serde_json::json!({
        "worker_id": worker_id, "token": machine_token, "nonce": nonce,
        "model_sha256": model_sha256, "protocol_version": protocol_version,
    });
    if let Some(engine) = engine_id {
        body["engine_id"] = serde_json::Value::from(engine);
    }
    let response = update_http_client()?.post(endpoint)
        .json(&body)
        .send().await.map_err(|_| crate::arena_link::UNREACHABLE)?;
    if !response.status().is_success() {
        return Err(crate::arena_link::refusal(response.status(), "Arena odmówiła przyjęcia gotowości lokalnego Workera"));
    }
    let value: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|e| crate::arena_link::body_error(e, "Nieprawidłowe potwierdzenie gotowości"))?;
    if value.get("authenticated").and_then(Value::as_bool) != Some(true)
        || value.get("source").and_then(Value::as_str) != Some("coordinator")
        || value.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || value.get("nonce").and_then(Value::as_str) != Some(nonce.as_str()) {
        return Err("Nieautoryzowana odpowiedź o gotowości Workera".into());
    }
    match value.get("state").and_then(Value::as_str) {
        Some("ready") => Ok("ready"),
        Some("blocked") => Ok("blocked"),
        _ => Err("Nieznana gotowość Workera".into()),
    }
}

/// Issue #375: send one observational WorkerUpdateEvent. The receipt only
/// says the coordinator stored history; it never authorizes installation,
/// releases a hold or changes any local journal.
#[allow(dead_code)]
pub(crate) async fn post_update_event(
    base: &str, worker_id: &str, machine_token: &str, event: Value,
) -> Result<(), String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let event_id = event.get("event_id").and_then(Value::as_str)
        .ok_or("Nieprawidłowe zdarzenie aktualizacji")?.to_owned();
    let endpoint = coordinator_endpoint(base, "update-event")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce, "event": event,
        }))
        .send().await.map_err(|_| "Arena jest niedostępna dla historii aktualizacji")?;
    if !response.status().is_success() {
        return Err("Arena odrzuciła zdarzenie aktualizacji".into());
    }
    let value: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|_| "Nieprawidłowe potwierdzenie zdarzenia".to_owned())?;
    if value.get("authenticated").and_then(Value::as_bool) != Some(true)
        || value.get("source").and_then(Value::as_str) != Some("coordinator")
        || value.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || value.get("nonce").and_then(Value::as_str) != Some(nonce.as_str())
        || value.get("event_id").and_then(Value::as_str) != Some(event_id.as_str())
        || !matches!(value.get("status").and_then(Value::as_str), Some("accepted" | "duplicate")) {
        return Err("Nieautoryzowane potwierdzenie zdarzenia aktualizacji".into());
    }
    Ok(())
}

/// Transmit a proposed local-model chess move to Arena. A returned ACK means
/// Arena durably RECEIVED it, not that the tournament applied a chess move.
/// No JS command exposes this method until the on-device GGUF engine exists.
#[allow(dead_code)]
pub(crate) async fn submit_my_inference_move(
    base: &str, worker_id: &str, machine_token: &str,
    job_id: &str, uci: &str,
) -> Result<&'static str, String> {
    submit_bound_inference_move(base, worker_id, machine_token, job_id, uci, None).await
}

pub(crate) fn inference_result_payload(job_id: &str, uci: &str, lease: Option<&str>) -> Result<Value, String> {
    if !valid_worker_id(job_id) { return Err("Invalid result job".into()); }
    crate::android_local_llama::parse_exact_uci_answer(uci)?;
    match lease {
        None => Ok(serde_json::json!({"version":1,"job_id":job_id,"uci":uci})),
        Some(value) if crate::android_model_cache::valid_digest(value) =>
            Ok(serde_json::json!({"version":2,"job_id":job_id,"uci":uci,"lease_token":value})),
        Some(_) => Err("Invalid fencing lease".into()),
    }
}

pub(crate) async fn submit_bound_inference_move(
    base: &str, worker_id: &str, machine_token: &str, job_id: &str, uci: &str,
    lease: Option<&str>,
) -> Result<&'static str, String> {
    if !valid_worker_id(worker_id) || !valid_worker_id(job_id)
        || machine_token.is_empty() {
        return Err("Nieprawidłowa tożsamość wyniku inferencji".into());
    }
    if !(4..=5).contains(&uci.len())
        || !uci.is_ascii()
        || !uci.bytes().all(|b|
            matches!(b, b'a'..=b'h' | b'1'..=b'8' | b'q' | b'r' | b'n')) {
        return Err("Nieprawidłowa składnia UCI".into());
    }
    let endpoint = coordinator_endpoint(base, "job-result")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce,
            "result": inference_result_payload(job_id, uci, lease)?,
        }))
        .send().await.map_err(|_| crate::arena_link::UNREACHABLE)?;
    if !response.status().is_success() {
        return Err(crate::arena_link::refusal(response.status(), "Arena odrzuciła nielegalny lub nieaktualny ruch"));
    }
    let body: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|e| crate::arena_link::body_error(e, "Nieprawidłowe potwierdzenie wyniku"))?;
    if body.get("authenticated").and_then(Value::as_bool) != Some(true)
        || body.get("source").and_then(Value::as_str) != Some("coordinator")
        || body.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || body.get("nonce").and_then(Value::as_str) != Some(nonce.as_str())
        || body.get("job_id").and_then(Value::as_str) != Some(job_id) {
        return Err("Nieautoryzowane potwierdzenie wyniku".into());
    }
    match body.get("state").and_then(Value::as_str) {
        Some("received_not_applied") => Ok("received_not_applied"),
        Some("already_received") => Ok("already_received"),
        _ => Err("Nieznany status wyniku".into()),
    }
}

/// Read a pre-assigned inference job. This is transport only: an Android
/// local GGUF runtime must validate model bytes and accept the job before
/// inference can start. JS never receives the machine token or model paths.
#[allow(dead_code)]
pub(crate) async fn fetch_my_inference_job(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<Value, String> {
    let reply = fetch_native_inference_job(base, worker_id, machine_token).await?;
    if reply.get("job").and_then(|j| j.get("version")).and_then(Value::as_u64) == Some(4) {
        return Ok(serde_json::json!({"state": "blocked"}));
    }
    Ok(reply)
}

#[cfg(target_os = "android")]
pub(crate) async fn offer_supervisor_handoff(
    base: &str, worker_id: &str, machine_token: &str, job_id: &str, lease_token: &str,
) -> Result<(), String> {
    use sha2::{Digest, Sha256};
    if !valid_worker_id(worker_id) || !valid_worker_id(job_id) || machine_token.is_empty()
        || !crate::android_model_cache::valid_digest(lease_token)
    {
        return Err("Nieprawidłowa tożsamość przekazania zadania".into());
    }
    let endpoint = coordinator_endpoint(base, "native-stop-handoff")?;
    let nonce = random_nonce()?;
    let lease_sha256 = crate::hexfmt::hex(Sha256::digest(lease_token.as_bytes()));
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce,
            "job_id": job_id, "lease_token": lease_token,
        }))
        .send().await.map_err(|_| "Brak potwierdzenia przekazania zadania")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Arena odmówiła przekazania zadania nadzorcy".into());
    }
    let body: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|_| "Nieprawidłowe potwierdzenie przekazania zadania".to_owned())?;
    if body != serde_json::json!({
        "authenticated": true, "source": "coordinator", "worker_id": worker_id,
        "nonce": nonce, "state": "handoff_offered", "job_id": job_id,
        "lease_sha256": lease_sha256,
    }) {
        return Err("Potwierdzenie przekazania nie należy do tej dzierżawy".into());
    }
    Ok(())
}

#[cfg(target_os = "android")]
pub(crate) async fn fetch_supervised_handoff_status(
    base: &str, worker_id: &str, token: &str,
    handoff: &crate::android_supervisor_handoff::Handoff,
) -> Result<crate::android_supervisor_handoff::HandoffStatus, String> {
    handoff.verify_binding(base, worker_id)?;
    let endpoint = coordinator_endpoint(base, "native-stop-handoff-status")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": token, "nonce": nonce,
            "job_id": handoff.job_id(), "lease_sha256": handoff.lease_sha256(),
        }))
        .send().await.map_err(|_| "Brak statusu nadzorowanego zadania")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Nie można uzgodnić nadzorowanego zadania".into());
    }
    let body = crate::bounded_json_response(response, 4096).await
        .map_err(|_| "Nieprawidłowy status nadzorowanego zadania")?;
    crate::android_supervisor_handoff::verify_status_reply(handoff, &nonce, &body)
}

pub(crate) async fn fetch_native_inference_job(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<Value, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let endpoint = coordinator_endpoint(base, "job-poll")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce,
        }))
        .send().await.map_err(|_| crate::arena_link::UNREACHABLE)?;
    if !response.status().is_success() {
        return Err(crate::arena_link::refusal(response.status(), "Arena odmówiła odczytu zadania"));
    }
    let body: Value = crate::bounded_json_response(response, 32 * 1024).await
        .map_err(|e| crate::arena_link::body_error(e, "Nieprawidłowa odpowiedź zadania"))?;
    if body.get("authenticated").and_then(Value::as_bool) != Some(true)
        || body.get("source").and_then(Value::as_str) != Some("coordinator")
        || body.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || body.get("nonce").and_then(Value::as_str) != Some(nonce.as_str()) {
        return Err("Odpowiedź zadania nie należy do tego telefonu".into());
    }
    match body.get("state").and_then(Value::as_str) {
        Some("none" | "blocked" | "expired" | "awaiting_arena") => {
            if body.get("job").is_some() {
                return Err("Nieaktywna kolejka ujawnia obce zadanie".into());
            }
            Ok(serde_json::json!({
                "state": body.get("state").and_then(Value::as_str).unwrap_or("blocked")
            }))
        }
        Some("assigned") => {
            let job = body.get("job").and_then(Value::as_object)
                .ok_or("Brak zatwierdzonego zadania".to_owned())?;
            let version = job.get("version").and_then(Value::as_u64)
                .ok_or("Brak wersji protokołu".to_owned())?;
            if !matches!((version, job.len()), (1, 6) | (2, 7) | (3, 8) | (4, 9) | (5, 10)) {
                return Err("Niezgodny format zadania".into());
            }
            // #869: v5 = v4 + the packaged engine it must run on.
            if version == 5 && !matches!(job.get("engine_id").and_then(Value::as_str), Some("llama.cpp" | "nord")) {
                return Err("Nieznany silnik zadania".into());
            }
            let job_id = job.get("job_id").and_then(Value::as_str)
                .ok_or("Brak ID zadania".to_owned())?;
            let fen = job.get("fen").and_then(Value::as_str)
                .ok_or("Brak FEN".to_owned())?;
            let digest = job.get("model_sha256").and_then(Value::as_str)
                .ok_or("Brak SHA-256 modelu".to_owned())?;
            let max_tokens = job.get("max_tokens").and_then(Value::as_u64)
                .ok_or("Brak limitu tokenów".to_owned())?;
            let timeout = job.get("timeout_seconds").and_then(Value::as_u64)
                .ok_or("Brak limitu czasu".to_owned())?;
            if !valid_worker_id(job_id)
                || fen.len() > 120 || fen.split(' ').count() != 6
                || !fen.bytes().all(|b| b.is_ascii_alphanumeric()
                    || matches!(b, b'/' | b' ' | b'-'))
                || digest.len() != 64 || !digest.bytes().all(|b|
                    b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                || !(1..=1024).contains(&max_tokens)
                || !(1..=600).contains(&timeout) {
                return Err("Arena przysłała nieprawidłowe zadanie".into());
            }
            if version >= 3 && !matches!(job.get("variant").and_then(Value::as_str), Some("standard" | "elimination")) {
                return Err("Nieznany wariant szachów".into());
            }
            if version >= 4 && !job.get("lease_token").and_then(Value::as_str)
                .is_some_and(crate::android_model_cache::valid_digest) {
                return Err("Nieprawidłowy token dzierżawy v4".into());
            }
            if version >= 2 {
                let legal = job.get("legal_moves").and_then(Value::as_array)
                    .ok_or("Arena nie podała legalnych ruchów")?;
                if legal.is_empty() || legal.len() > 256 {
                    return Err("Nieprawidłowa liczba ruchów z Areny".into());
                }
                let mut previous: Option<&str> = None;
                for item in legal {
                    let uci = item.as_str()
                        .ok_or("Nieprawidłowy typ legalnego ruchu")?;
                    let b = uci.as_bytes();
                    if !(b.len() == 4 || b.len() == 5)
                        || !(b'a'..=b'h').contains(&b[0])
                        || !(b'1'..=b'8').contains(&b[1])
                        || !(b'a'..=b'h').contains(&b[2])
                        || !(b'1'..=b'8').contains(&b[3])
                        || (b.len() == 5
                            && !matches!(b[4], b'q' | b'r' | b'b' | b'n'))
                        || previous.is_some_and(|p| p >= uci) {
                        return Err("Nieprawidłowa lista ruchów z Areny".into());
                    }
                    previous = Some(uci);
                }
            }
            Ok(serde_json::json!({
                "state": "assigned", "job": job,
            }))
        }
        _ => Err("Nieznany stan zadania".into()),
    }
}

#[allow(dead_code)]
pub(crate) fn verify_assigned_model_source_reply(
    body: &Value, worker_id: &str, nonce: &str, assigned_digest: &str,
) -> Result<crate::android_model_source::ApprovedGguf, String> {
    if nonce.len() != 32 || !nonce.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || body.get("authenticated").and_then(Value::as_bool) != Some(true)
        || body.get("source").and_then(Value::as_str) != Some("coordinator")
        || body.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || body.get("nonce").and_then(Value::as_str) != Some(nonce)
        || body.get("state").and_then(Value::as_str) != Some("approved_metadata_only") {
        return Err("Niezaufana odpowiedź rejestru GGUF".into());
    }
    let model = body.get("model").and_then(Value::as_object)
        .ok_or("Brak zatwierdzonych metadanych modelu")?;
    if model.len() != 6
        || !["model_id", "version_id", "decision_id", "sha256", "size_bytes", "source_url"]
            .iter().all(|field| model.contains_key(*field))
        || model.get("model_id").and_then(Value::as_u64).filter(|v| *v > 0).is_none()
        || model.get("version_id").and_then(Value::as_u64).filter(|v| *v > 0).is_none()
        || model.get("decision_id").and_then(Value::as_u64).filter(|v| *v > 0).is_none() {
        return Err("Nieprawidłowy format wpisu GGUF".into());
    }
    let approved = crate::android_model_source::ApprovedGguf {
        model_id: model["model_id"].as_u64().ok_or("Missing model ID")?,
        version_id: model["version_id"].as_u64().ok_or("Missing version ID")?,
        decision_id: model["decision_id"].as_u64().ok_or("Missing admission decision ID")?,
        sha256: model.get("sha256").and_then(Value::as_str)
            .ok_or("Brak SHA-256 wpisu GGUF")?.to_owned(),
        size_bytes: model.get("size_bytes").and_then(Value::as_u64)
            .ok_or("Brak rozmiaru GGUF")?,
        source_url: model.get("source_url").and_then(Value::as_str)
            .ok_or("Brak adresu źródła GGUF")?.to_owned(),
    };
    crate::android_model_source::bind_approved_model_to_job(assigned_digest, &approved)?;
    Ok(approved)
}

/// Obtain a registry entry ONLY for the currently authenticated, leased job.
/// A before/after poll detects revoked or changed assignments. This transport
/// does not invoke the Android downloader or return any secret to JavaScript.
#[allow(dead_code)]
pub(crate) async fn fetch_my_approved_gguf(
    base: &str, worker_id: &str, machine_token: &str,
    expected_job: &Value,
) -> Result<crate::android_model_source::ApprovedGguf, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let previous = fetch_native_inference_job(base, worker_id, machine_token).await?;
    let assigned_digest = previous.get("job")
        .filter(|_| previous.get("state").and_then(Value::as_str) == Some("assigned"))
        .filter(|job| *job == expected_job)
        .and_then(|job| job.get("model_sha256")).and_then(Value::as_str)
        .ok_or("Brak aktywnego przydziału modelu")?;
    let nonce = random_nonce()?;
    let endpoint = coordinator_endpoint(base, "model-source")?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce
        }))
        .send().await.map_err(|_| crate::arena_link::UNREACHABLE)?;
    if !response.status().is_success() {
        return Err(crate::arena_link::refusal(response.status(), "Arena odmówiła udostępnienia metadanych modelu"));
    }
    let body: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|e| crate::arena_link::body_error(e, "Nieprawidłowa odpowiedź rejestru GGUF"))?;
    let approved = verify_assigned_model_source_reply(
        &body, worker_id, &nonce, assigned_digest)?;
    let current = fetch_native_inference_job(base, worker_id, machine_token).await?;
    if current != previous || current.get("state").and_then(Value::as_str) != Some("assigned") {
        return Err("Przydział modelu zmienił się podczas odczytu rejestru".into());
    }
    Ok(approved)
}

/// #1022: what the Arena is doing right now for this Worker. Display only:
/// a closed-form code, small numbers and a model name; anything else is dropped.
/// Null = an older Arena or an unusable answer; the page then shows local state.
fn worker_activity(body: &Value) -> Value {
    let Some(activity) = body.get("activity").and_then(Value::as_object) else { return Value::Null };
    let Some(state) = activity.get("state").and_then(Value::as_str).filter(|state|
        (1..=32).contains(&state.len()) && state.bytes().all(|b| b.is_ascii_lowercase() || b == b'_'))
        else { return Value::Null };
    let mut view = serde_json::Map::new();
    view.insert("state".into(), state.into());
    for key in ["tournament_id", "game", "games", "move", "question", "elapsed_seconds"] {
        if let Some(number) = activity.get(key).and_then(Value::as_u64).filter(|n| *n < 1_000_000_000) {
            view.insert(key.into(), number.into());
        }
    }
    if let Some(color) = activity.get("color").and_then(Value::as_str)
        .filter(|color| matches!(*color, "white" | "black")) {
        view.insert("color".into(), color.into());
    }
    if let Some(model) = activity.get("model").and_then(Value::as_str) {
        let model: String = model.chars().filter(|c| !c.is_control()).take(96).collect();
        view.insert("model".into(), model.into());
    }
    Value::Object(view)
}

/// The Arena owns chess state. Return the FEN only when the authenticated
/// coordinator explicitly binds it to THIS worker's active job. A general
/// /api/live snapshot is deliberately not accepted.
#[allow(dead_code)]
pub(crate) async fn fetch_worker_board_view(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<Value, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let endpoint = coordinator_endpoint(base, "board-view")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce
        }))
        .send().await.map_err(|_| "Brak połączenia z podglądem Areny")?;
    if !response.status().is_success() {
        return Err("Arena odmówiła podglądu partii".into());
    }
    let body: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|_| "Nieprawidłowy podgląd partii".to_owned())?;
    if body.get("authenticated").and_then(Value::as_bool) != Some(true)
        || body.get("source").and_then(Value::as_str) != Some("coordinator")
        || body.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || body.get("nonce").and_then(Value::as_str) != Some(nonce.as_str()) {
        return Err("Odpowiedź podglądu nie należy do Workera".into());
    }
    match body.get("active").and_then(Value::as_bool) {
        Some(false) => {
            // Never forward an unexpected FEN or job when no job is active.
            if body.get("fen").is_some() || body.get("job_id").is_some() {
                return Err("Nieaktywny podgląd zawiera cudzą partię".into());
            }
            Ok(serde_json::json!({"active": false, "state": "inactive",
                "activity": worker_activity(&body)}))
        }
        Some(true) => {
            let fen = body.get("fen").and_then(Value::as_str)
                .ok_or("Brak pozycji aktywnej partii")?;
            let job = body.get("job_id").and_then(Value::as_str)
                .ok_or("Brak identyfikatora aktywnej partii")?;
            if !valid_worker_id(job) || fen.len() > 120 || fen.split(' ').count() != 6
                || !fen.bytes().all(|b| b.is_ascii_alphanumeric()
                    || matches!(b, b'/' | b' ' | b'-')) {
                return Err("Nieprawidłowe dane aktywnej partii".into());
            }
            let str_field = |key: &str| -> String {
                body.get(key).and_then(Value::as_str).unwrap_or("")
                    .chars().take(96).collect()
            };
            let last = str_field("last_move_uci");
            let last = if (4..=5).contains(&last.len()) && last.bytes().all(|b|
                b.is_ascii_lowercase() || (b'1'..=b'8').contains(&b)) {
                last
            } else { String::new() };
            Ok(serde_json::json!({
                "active": true, "fen": fen, "job_id": job,
                "white": str_field("white"), "black": str_field("black"),
                "model": str_field("model"), "stage": str_field("stage"),
                "last_move_uci": last,
                "activity": worker_activity(&body),
            }))
        }
        _ => Err("Nieprawidłowy status partii Workera".into()),
    }
}

/// Read-only resume readiness. A checkpoint on the coordinator is not proof
/// that this Android app has accepted or started inference. All network
/// metadata is validated against the machine token + nonce.
#[allow(dead_code)]
pub(crate) async fn fetch_resume_status(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<&'static str, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak tożsamości Workera do wznowienia".into());
    }
    let endpoint = coordinator_endpoint(base, "update-resume-status")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce,
        }))
        .send().await.map_err(|_| "Brak odpowiedzi koordynatora wznowienia")?;
    if !response.status().is_success() {
        return Err("Koordynator odmówił sprawdzenia wznowienia".into());
    }
    let value: Value = crate::bounded_json_response(response, 4096).await
        .map_err(|_| "Nieprawidłowa odpowiedź wznowienia".to_owned())?;
    if value.get("authenticated").and_then(Value::as_bool) != Some(true)
        || value.get("source").and_then(Value::as_str) != Some("coordinator")
        || value.get("worker_id").and_then(Value::as_str) != Some(worker_id)
        || value.get("nonce").and_then(Value::as_str) != Some(nonce.as_str())
        || value.get("resume_available").and_then(Value::as_bool) != Some(false) {
        return Err("Niepotwierdzona gotowość Workera do wznowienia".into());
    }
    match value.get("state").and_then(Value::as_str) {
        Some("no_checkpoint") => Ok("no_checkpoint"),
        Some("waiting_update_reconciliation") => Ok("waiting_update_reconciliation"),
        Some("blocked") => Ok("blocked"),
        Some("awaiting_local_engine") => Ok("awaiting_local_engine"),
        _ => Err("Nieznany stan gotowości do wznowienia".into()),
    }
}

/// Future native executor may poll while inference is active, then stop at a
/// safe checkpoint and transmit a *separately verified* acknowledgment.
/// This function does not stop execution or claim the worker is idle.
#[allow(dead_code)]
pub(crate) async fn poll_pause_instruction(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<StopInstruction, String> {
    if !valid_worker_id(worker_id) || machine_token.is_empty() {
        return Err("Brak zaufanej tożsamości Workera".into());
    }
    let endpoint = coordinator_endpoint(base, "update-pause-poll")?;
    let nonce = random_nonce()?;
    let reply = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce
        }))
        .send().await.map_err(|_| crate::arena_link::UNREACHABLE)?;
    if !reply.status().is_success() {
        return Err(crate::arena_link::refusal(reply.status(), "Koordynator nie potwierdził polecenia pauzy"));
    }
    let body: Value = crate::bounded_json_response(reply, 4096).await
        .map_err(|e| crate::arena_link::body_error(e, "Nieprawidłowa odpowiedź koordynatora"))?;
    verify_pause_poll_reply(&body, worker_id, &nonce)
}

#[cfg(any(target_os = "android", all(test, unix)))]
#[allow(dead_code)]
pub(crate) struct VerifiedSupervisedStop(crate::android_native_stop_outbox::StopReport);

#[cfg(any(target_os = "android", all(test, unix)))]
#[allow(dead_code)]
impl VerifiedSupervisedStop {
    pub(crate) fn into_report(self) -> crate::android_native_stop_outbox::StopReport {
        self.0
    }

    pub(crate) fn verify_handoff(
        &self, base: &str, worker_id: &str,
        handoff: &crate::android_supervisor_handoff::Handoff,
    ) -> Result<(), String> {
        use sha2::{Digest, Sha256};
        handoff.verify_binding(base, worker_id)?;
        let (job, _, lease) = self.0.recovery_identity(base, worker_id)
            .map_err(|_| "Niezgodne przekazanie nadzorowanego STOP")?;
        if job != handoff.job_id() || crate::hexfmt::hex(Sha256::digest(lease.as_bytes())) != handoff.lease_sha256() {
            return Err("Dowód STOP dotyczy innej generacji".into());
        }
        Ok(())
    }

    fn verify(
        base: &str, worker_id: &str, nonce: &str, instruction: &StopInstruction, body: &Value,
    ) -> Result<Option<Self>, String> {
        use sha2::{Digest, Sha256};
        let StopInstruction::NativeStopCheckpoint {
            job_id, request_id, lease_token_sha256,
        } = instruction else { return Err("Brak zgodnej instrukcji nadzorowanego STOP".into()); };
        let invalid = "Nieprawidłowy dowód nadzorowanego STOP";
        let fields = body.as_object().ok_or(invalid)?;
        if body.get("authenticated").and_then(Value::as_bool) != Some(true)
            || body.get("source").and_then(Value::as_str) != Some("coordinator")
            || body.get("worker_id").and_then(Value::as_str) != Some(worker_id)
            || body.get("nonce").and_then(Value::as_str) != Some(nonce)
        {
            return Err(invalid.into());
        }
        let state = body.get("state").and_then(Value::as_str);
        if state == Some("no_supervised_stop_proof") && fields.len() == 5 {
            return Ok(None);
        }
        let lease = body.get("lease_token").and_then(Value::as_str).ok_or(invalid)?;
        if fields.len() != 10 || state != Some("supervised_stop_verified")
            || body.get("job_id").and_then(Value::as_str) != Some(job_id.as_str())
            || body.get("request_id").and_then(Value::as_str) != Some(request_id.as_str())
            || body.get("lease_sha256").and_then(Value::as_str) != Some(lease_token_sha256.as_str())
            || crate::hexfmt::hex(Sha256::digest(lease.as_bytes())) != *lease_token_sha256
            || !body.get("checkpoint_sha256").and_then(Value::as_str)
                .is_some_and(crate::android_model_cache::valid_digest)
        {
            return Err(invalid.into());
        }
        let report = crate::android_native_stop_outbox::StopReport::bound(
            base, worker_id, job_id, request_id, lease,
        ).map_err(|_| invalid)?;
        Ok(Some(Self(report)))
    }
}

#[cfg(target_os = "android")]
pub(crate) async fn fetch_supervised_stop_proof(
    base: &str, worker_id: &str, machine_token: &str,
) -> Result<Option<VerifiedSupervisedStop>, String> {
    let instruction = poll_pause_instruction(base, worker_id, machine_token).await?;
    if !matches!(instruction, StopInstruction::NativeStopCheckpoint { .. }) {
        return Ok(None);
    }
    let endpoint = coordinator_endpoint(base, "native-stop-proof-poll")?;
    let nonce = random_nonce()?;
    let response = update_http_client()?.post(endpoint)
        .json(&serde_json::json!({
            "worker_id": worker_id, "token": machine_token, "nonce": nonce,
        }))
        .send().await.map_err(|_| "Nie udało się odczytać dowodu nadzorowanego STOP")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Arena odmówiła odczytu dowodu STOP".into());
    }
    let body: Value = crate::bounded_json_response(response, 4096).await?;
    VerifiedSupervisedStop::verify(base, worker_id, &nonce, &instruction, &body)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    const NONCE: &str = "00112233445566778899aabbccddeeff";
    #[test]
    fn worker_activity_keeps_only_the_known_display_fields() {
        assert_eq!(worker_activity(&json!({"active": false})), Value::Null);
        for state in [json!(""), json!("My move"), json!("a".repeat(33)), json!(7)] {
            assert_eq!(worker_activity(&json!({"activity": {"state": state}})), Value::Null);
        }
        assert_eq!(worker_activity(&json!({"activity": {
            "state": "opponent_move", "tournament_id": 10, "game": 1, "games": 2, "move": 14,
            "color": "black", "model": "Llama\n3.2", "elapsed_seconds": -1, "question": "2",
            "fen": "x", "job_id": "y", "worker_id": "z"
        }})), json!({"state": "opponent_move", "tournament_id": 10, "game": 1, "games": 2,
            "move": 14, "color": "black", "model": "Llama3.2"}));
        assert_eq!(worker_activity(&json!({"activity": {"state": "idle", "color": "red"}})),
            json!({"state": "idle"}));
    }

    #[test]
    #[cfg(unix)]
    fn supervised_stop_proof_matches_worker_nonce_instruction_and_lease() {
        use sha2::{Digest, Sha256};
        let lease = "a".repeat(64);
        let digest = crate::hexfmt::hex(Sha256::digest(lease.as_bytes()));
        let request = "1".repeat(32);
        let base = "https://arena.example/";
        let worker = "worker_12345678";
        let job = "job_12345678";
        let instruction = StopInstruction::NativeStopCheckpoint {
            job_id: job.into(), request_id: request.clone(), lease_token_sha256: digest.clone(),
        };
        let body = json!({
            "authenticated": true, "source": "coordinator", "nonce": NONCE, "worker_id": worker,
            "state": "supervised_stop_verified", "job_id": job, "request_id": request,
            "lease_token": lease, "lease_sha256": digest, "checkpoint_sha256": "b".repeat(64),
        });
        let proof = VerifiedSupervisedStop::verify(base, worker, NONCE, &instruction, &body)
            .unwrap().unwrap().into_report();
        assert_eq!(proof.recovery_identity(base, worker).unwrap(), (job, request.as_str(), lease.as_str()));
        for (field, invalid) in [
            ("nonce", json!("0".repeat(32))), ("worker_id", json!("worker_87654321")),
            ("job_id", json!("job_87654321")), ("request_id", json!("2".repeat(32))),
            ("lease_token", json!("c".repeat(64))), ("checkpoint_sha256", json!(null)),
        ] {
            let mut altered = body.clone();
            altered[field] = invalid;
            assert!(VerifiedSupervisedStop::verify(base, worker, NONCE, &instruction, &altered).is_err());
        }
    }

    #[test]
    fn journal_reconciliation_rejects_concurrent_attempts_until_cancelled() {
        let current = JournalReconciliation::start().unwrap();
        assert!(std::thread::spawn(|| JournalReconciliation::start().is_err()).join().unwrap());
        drop(current);
        assert!(JournalReconciliation::start().is_ok());
    }

    fn journal_init_reply() -> Value {
        json!({
            "contract_version": 1, "authenticated": true, "source": "coordinator",
            "worker_id": "worker_12345678", "nonce": NONCE, "fenced": true,
            "checked_at_unix_ms": 1_000_000, "install_allowed": false,
        })
    }

    fn verify_journal_init(reply: Value, started: u64, now: u64) -> Result<JournalInitAuthorization, String> {
        let body: JournalInitReply = serde_json::from_value(reply)
            .map_err(|_| "Nieprawidłowa odpowiedź HTTPS")?;
        body.verify(
            coordinator_endpoint("https://arena.example", "journal-init-acquire")?,
            "worker_12345678", &"a".repeat(43), NONCE.into(), started, now, None,
        )
    }

    #[test]
    fn baseline_request_rejects_legacy_reply_without_explicit_approval() {
        for (version, accepted) in [(None, false), (Some(10), true), (Some(11), false)] {
            let mut payload = journal_init_reply();
            if let Some(version) = version {
                payload["baseline_version"] = json!(version);
            }
            let reply: JournalInitReply = serde_json::from_value(payload).unwrap();
            let proof = reply.verify(
                coordinator_endpoint("https://arena.example", "journal-init-acquire").unwrap(),
                "worker_12345678", &"a".repeat(43), NONCE.into(), 999_000, 1_000_001, Some(10),
            );
            assert_eq!(proof.is_ok(), accepted);
        }
    }

    #[test]
    fn journal_init_authorization_is_bound_to_origin_worker_token_nonce_and_time() {
        let proof = verify_journal_init(journal_init_reply(), 999_000, 1_000_001).unwrap();
        assert_eq!(proof.nonce(), NONCE);
        assert!(proof.matches("https://arena.example/", "worker_12345678", &"a".repeat(43), 1_030_000));
        assert!(!proof.matches("https://another.example", "worker_12345678", &"a".repeat(43), 1_000_001));
        assert!(!proof.matches("https://arena.example", "worker_87654321", &"a".repeat(43), 1_000_001));
        assert!(!proof.matches("https://arena.example", "worker_12345678", &"b".repeat(43), 1_000_001));
        assert!(!proof.matches("https://arena.example", "worker_12345678", &"a".repeat(43), 1_030_001));
    }

    #[test]
    fn journal_init_rejects_conflicting_unknown_and_stale_fields() {
        for (field, value) in [
            ("contract_version", json!(2)),
            ("authenticated", json!(false)),
            ("source", json!("client")),
            ("worker_id", json!("worker_87654321")),
            ("nonce", json!("0".repeat(32))),
            ("fenced", json!(false)),
            ("install_allowed", json!(true)),
            ("checked_at_unix_ms", json!(1_005_001)),
            ("extra", json!(true)),
        ] {
            let mut response = journal_init_reply();
            response[field] = value;
            assert!(verify_journal_init(response, 999_000, 1_000_000).is_err(), "{field}");
        }
        assert!(verify_journal_init(journal_init_reply(), 1_005_001, 1_005_002).is_err());
        assert!(verify_journal_init(journal_init_reply(), 999_000, 1_030_001).is_err());
        assert!(verify_journal_init(journal_init_reply(), 1_000_002, 1_000_001).is_err());
        let original = journal_init_reply().to_string();
        let duplicated = original.replacen('{', "{\"nonce\":\"duplicate\",", 1);
        assert!(serde_json::from_str::<JournalInitReply>(&duplicated).is_err());
    }

    #[test]
    fn journal_init_rejects_bad_https_origin_and_unreachable_server() {
        for base in [
            "http://arena.example", "https://arena.example/path",
            "https://user@arena.example", "https://arena.example?x=y",
        ] {
            assert!(coordinator_endpoint(base, "journal-init-acquire").is_err());
        }
        let result = tauri::async_runtime::block_on(acquire_journal_init(
            "https://[::1]", "worker_12345678", &"a".repeat(43),
        ));
        assert!(result.is_err());
    }
    fn reply() -> Value {
        json!({
            "state": "idle_confirmed", "authenticated": true,
            "source": "coordinator", "worker_id": "worker_12345678",
            "nonce": NONCE, "active_tasks": 0,
            "checked_at_unix_ms": 1_000_000
        })
    }
    #[test]
    fn requires_all_authenticated_fresh_idle_evidence() {
        assert!(fresh_authenticated_idle(&reply(), "worker_12345678", NONCE, 1_010_000));
    }
    #[test]
    fn rejects_replay_stale_future_wrong_worker_and_tasks() {
        let r = reply();
        assert!(!fresh_authenticated_idle(&r, "worker_12345678", NONCE, 1_030_001));
        assert!(!fresh_authenticated_idle(&r, "worker_12345678", NONCE, 994_999));
        assert!(!fresh_authenticated_idle(&r, "worker_98765432", NONCE, 1_000_000));
        assert!(!fresh_authenticated_idle(&r, "worker_12345678", "a".repeat(32).as_str(), 1_000_000));
        for (key, value) in [
            ("state", json!("running")),
            ("authenticated", json!(false)),
            ("source", json!("worker")),
            ("active_tasks", json!(1)),
            ("checked_at_unix_ms", json!(null)),
        ] {
            let mut changed = reply();
            changed[key] = value;
            assert!(!fresh_authenticated_idle(&changed, "worker_12345678", NONCE, 1_000_000));
        }
    }
    #[test]
    fn rejects_legacy_or_incomplete_server_answers() {
        assert!(!fresh_authenticated_idle(&json!({"state":"idle_confirmed"}),
            "worker_12345678", NONCE, 1_000_000));
        assert!(!fresh_authenticated_idle(&json!({"state":"unknown"}),
            "worker_12345678", NONCE, 1_000_000));
        assert!(!fresh_authenticated_idle(&reply(),
            "worker_12345678", "invalid-nonce", 1_000_000));
    }
    #[test]
    fn reservation_requires_bound_nonce_and_bounded_lifetime() {
        let response = json!({
            "state": "reserved", "authenticated": true,
            "source": "coordinator", "worker_id": "worker_12345678",
            "nonce": NONCE, "install_allowed": false,
            "hold_token": "c".repeat(64), "expires_at_unix_ms": 1_300_000
        });
        let hold = verify_reservation_reply(&response, "worker_12345678", NONCE, 1_000_000).unwrap();
        assert_eq!(hold.token.len(), 64);
        assert_eq!(hold.expires_at_unix_ms, 1_300_000);
        for (key, changed) in [
            ("state", json!("idle_confirmed")),
            ("authenticated", json!(false)),
            ("source", json!("worker")),
            ("nonce", json!("a".repeat(32))),
            ("worker_id", json!("worker_87654321")),
            ("hold_token", json!("invalid")),
            ("install_allowed", json!(true)),
            ("expires_at_unix_ms", json!(1_500_000)),
        ] {
            let mut forged = response.clone();
            forged[key] = changed;
            assert!(verify_reservation_reply(&forged, "worker_12345678", NONCE, 1_000_000).is_err());
        }
        assert!(verify_reservation_reply(&response, "worker_12345678", NONCE, 1_300_001).is_err());
        assert!(verify_reservation_reply(&response, "worker_12345678", NONCE, 1_297_000).is_err());
    }
    #[test]
    fn release_requires_the_exact_hold_and_committed_timestamp() {
        let hold = "a".repeat(64);
        let digest = crate::hexfmt::hex(Sha256::digest(hold.as_bytes()));
        assert!(!release_matches_hold(&serde_json::json!({}), &hold));
        let receipt = serde_json::json!({"hold_sha256":digest,"released_at_unix_ms":10});
        assert!(release_matches_hold(&receipt, &hold));
        assert!(!release_matches_hold(&receipt, &"b".repeat(64)));
    }

    #[test]
    fn release_is_never_conflated_with_idle_or_install_permission() {
        let response = json!({
            "state": "unknown", "released": true, "authenticated": true,
            "source": "coordinator", "worker_id": "worker_12345678",
            "nonce": NONCE, "install_allowed": false
        });
        assert!(verify_release_reply(&response, "worker_12345678", NONCE));
        for (key, changed) in [
            ("state", json!("idle_confirmed")),
            ("released", json!(false)),
            ("authenticated", json!(false)),
            ("nonce", json!("f".repeat(32))),
            ("install_allowed", json!(true))
        ] {
            let mut forged = response.clone();
            forged[key] = changed;
            assert!(!verify_release_reply(&forged, "worker_12345678", NONCE));
        }
    }
    #[test]
    fn authenticated_update_transport_rejects_untrusted_destinations() {
        assert!(coordinator_endpoint("https://arena.example/", "update-reserve").is_ok());
        for base in [
            "http://arena.example/", "https://arena.example:8090/",
            "https://user:password@arena.example/", "https://arena.example/other",
            "https://arena.example/?q=1", "https://arena.example/#fragment",
            "file:///tmp/worker", "https://arena.example.evil/anything",
        ] {
            assert!(coordinator_endpoint(base, "update-reserve").is_err(), "{base}");
        }
        assert!(coordinator_endpoint("https://arena.example/", "update-hold-status").is_ok());
        assert!(coordinator_endpoint("https://arena.example/", "install").is_err());
        assert!(!valid_worker_id("invalid"));
        assert!(valid_worker_id("worker_12345678"));
    }

    #[test]
    fn stop_poll_requires_exact_authenticated_instruction_and_nonce() {
        let reply = json!({
            "authenticated": true, "source": "coordinator",
            "worker_id": "worker_12345678", "nonce": NONCE,
            "install_allowed": false,
            "instruction": {
                "action": "stop_checkpoint",
                "job_id": "job_12345678", "request_id": "a".repeat(32)
            },
        });
        assert_eq!(
            verify_pause_poll_reply(&reply, "worker_12345678", NONCE).unwrap(),
            StopInstruction::StopCheckpoint {
                job_id: "job_12345678".into(), request_id: "a".repeat(32)
            }
        );
        for (key, forged) in [
            ("authenticated", json!(false)),
            ("source", json!("worker")),
            ("worker_id", json!("worker_87654321")),
            ("nonce", json!("f".repeat(32))),
            ("install_allowed", json!(true)),
        ] {
            let mut r = reply.clone();
            r[key] = forged;
            assert!(verify_pause_poll_reply(&r, "worker_12345678", NONCE).is_err());
        }
        for forged in [
            json!({"action": "stop_checkpoint", "job_id": "invalid",
                   "request_id": "a".repeat(32)}),
            json!({"action": "stop_checkpoint", "job_id": "job_12345678",
                   "request_id": "not-a-request"}),
            json!({"action": "resume", "job_id": "job_12345678"}),
            json!({"action": "none", "hold_token": "secret"}),
        ] {
            let mut r = reply.clone();
            r["instruction"] = forged;
            assert!(verify_pause_poll_reply(&r, "worker_12345678", NONCE).is_err());
        }
        for action in ["none", "await_reconciliation", "blocked"] {
            let mut r = reply.clone();
            r["instruction"] = json!({"action": action});
            assert!(verify_pause_poll_reply(&r, "worker_12345678", NONCE).is_ok());
        }
        assert!(coordinator_endpoint("https://arena.example/", "update-pause-poll").is_ok());
    }

    #[test]
    fn random_nonce_uses_os_rng_and_is_correctly_encoded() {
        let a = random_nonce().unwrap();
        let b = random_nonce().unwrap();
        assert_ne!(a, b);
        assert_eq!(a.len(), 32);
        assert!(a.bytes().all(|c| c.is_ascii_hexdigit()));
    }
}

#[cfg(all(test, unix))]
#[test]
fn stop_recovery_reply_is_strictly_bound() {
    let v = serde_json::json!({"authenticated":true,"source":"coordinator","worker_id":"worker_1234",
        "nonce":"nonce","job_id":"job_12345678","request_id":"request",
        "state":"stop_recovery_validated","install_allowed":false,"dispatch_allowed":false});
    let reply: StopRecoveryReply = serde_json::from_value(v.clone()).unwrap();
    assert!(reply.matches("worker_1234","nonce","job_12345678","request"));
    for (field, wrong) in [
        ("authenticated", serde_json::json!(false)), ("source", serde_json::json!("other")),
        ("worker_id", serde_json::json!("other")), ("nonce", serde_json::json!("other")),
        ("job_id", serde_json::json!("other")), ("request_id", serde_json::json!("other")),
        ("state", serde_json::json!("other")), ("install_allowed", serde_json::json!(true)),
        ("dispatch_allowed", serde_json::json!(true)),
    ] {
        let mut bad = v.clone();
        bad[field] = wrong;
        let reply: StopRecoveryReply = serde_json::from_value(bad).unwrap();
        assert!(!reply.matches("worker_1234","nonce","job_12345678","request"));
    }
}

#[cfg(all(test, unix))]
pub(crate) async fn test_unavailable_stop_transport(
    report: crate::android_native_stop_outbox::StopReport,
) -> Result<(), String> {
    // Reserve a loopback port and drop the connection immediately: deterministic
    // real TLS transport failure, no DNS, external network or production token.
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap();
    listener.set_nonblocking(true).unwrap();
    let peer = std::thread::spawn(move || {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
        loop {
            match listener.accept() {
                Ok((stream, _)) => { drop(stream); return true; }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock
                    && std::time::Instant::now() < deadline => std::thread::sleep(std::time::Duration::from_millis(5)),
                _ => return false,
            }
        }
    });
    let endpoint = reqwest::Url::parse(&format!("https://{address}/api/remote-workers/native-stop-recovery")).unwrap();
    let client = crate::tls::client_builder().no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(4)).build().unwrap();
    let result = stop_request_at(endpoint, client, StopRoute::Recovery,
        "https://127.0.0.1", "worker_1234", "synthetic-token", &random_nonce().unwrap(), &report).await
        .map(|_| ()).map_err(StopTransportError::message);
    assert!(peer.join().unwrap(), "test must reach the loopback transport");
    result
}

#[cfg(all(test, unix))]
mod stop_transport_tests {
    use super::*;
    use crate::android_native_stop_outbox::StopReport;
    const BASE: &str = "https://arena.example";
    const WORKER: &str = "worker_1234";
    const NONCE: &str = "0123456789abcdef0123456789abcdef";

    fn report() -> StopReport {
        StopReport::bound(BASE, WORKER, "job_12345678", &"a".repeat(32), &"b".repeat(64)).unwrap()
    }
    fn reply(received: bool) -> Value {
        let mut v = serde_json::json!({"authenticated":true,"source":"coordinator","worker_id":WORKER,
            "nonce":NONCE,"job_id":"job_12345678","request_id":"a".repeat(32),
            "state":"stop_recovery_validated","install_allowed":false,"dispatch_allowed":false});
        if received {
            v["state"] = serde_json::json!("stop_report_received");
            v["lease_sha256"] = serde_json::json!(crate::hexfmt::hex(Sha256::digest("b".repeat(64).as_bytes())));
        }
        v
    }

    #[test]
    fn recovery_and_report_have_distinct_strict_contracts() {
        let r = report();
        let active = serde_json::to_vec(&reply(false)).unwrap();
        let received = serde_json::to_vec(&reply(true)).unwrap();
        assert!(matches!(parse_stop_reply(StopRoute::Recovery, BASE, WORKER, NONCE, &r, &active), Ok(StopRecoveryOutcome::Active)));
        assert!(parse_stop_reply(StopRoute::Report, BASE, WORKER, NONCE, &r, &active).is_err());
        for route in [StopRoute::Recovery, StopRoute::Report] {
            match parse_stop_reply(route, BASE, WORKER, NONCE, &r, &received).unwrap() {
                StopRecoveryOutcome::Received(proof) => assert!(proof.matches_report(&r)),
                StopRecoveryOutcome::Active => panic!("receipt must not become active"),
            }
            for field in ["nonce","worker_id","job_id","request_id","lease_sha256","authenticated","source","dispatch_allowed","install_allowed","state"] {
                let mut v = reply(true);
                v[field] = Value::Null;
                assert!(parse_stop_reply(route, BASE, WORKER, NONCE, &r, &serde_json::to_vec(&v).unwrap()).is_err());
            }
            let duplicate = format!("{{\"nonce\":\"{}\",{}", NONCE, &String::from_utf8_lossy(&received)[1..]);
            assert!(parse_stop_reply(route, BASE, WORKER, NONCE, &r, duplicate.as_bytes()).is_err());
            assert!(parse_stop_reply(route, BASE, WORKER, NONCE, &r, &vec![b' ';4097]).is_err());
        }
        assert!(parse_stop_reply(StopRoute::Recovery, "https://other.example", WORKER, NONCE, &r, &received).is_err());
        assert!(parse_stop_reply(StopRoute::Recovery, BASE, WORKER, "bad", &r, &active).is_err());
        let duplicate = format!("{{\"authenticated\":true,{}", &String::from_utf8_lossy(&active)[1..]);
        assert!(parse_stop_reply(StopRoute::Recovery, BASE, WORKER, NONCE, &r, duplicate.as_bytes()).is_err());
    }

    #[test]
    fn stop_endpoints_require_https_origin() {
        for route in ["native-stop-report", "native-stop-recovery"] {
            assert!(coordinator_endpoint(BASE, route).is_ok());
            for base in ["http://arena.example","https://arena.example/path","https://user@arena.example","https://arena.example:8443","https://arena.example?x=y"] {
                assert!(coordinator_endpoint(base, route).is_err());
            }
        }
    }

    // Private test seam uses a local HTTP server; public entry points only
    // construct HTTPS endpoints and a no-redirect client.
    async fn local_reply(status: &str, body: Vec<u8>, route: StopRoute) -> Result<StopRecoveryOutcome, StopTransportError> {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let status = status.to_owned();
        let peer = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream.set_read_timeout(Some(std::time::Duration::from_secs(3))).unwrap();
            let mut request = Vec::new();
            let mut buf = [0; 1024];
            loop {
                let n = stream.read(&mut buf).unwrap();
                assert!(n > 0);
                request.extend_from_slice(&buf[..n]);
                if let Some(end) = request.windows(4).position(|w| w == b"\r\n\r\n") {
                    let headers = String::from_utf8_lossy(&request[..end]);
                    let length: usize = headers.lines().find_map(|line| {
                        let (key, value) = line.split_once(':')?;
                        if key.eq_ignore_ascii_case("content-length") { value.trim().parse().ok() } else { None }
                    }).unwrap();
                    if request.len() >= end + 4 + length {
                        let json: Value = serde_json::from_slice(&request[end+4..end+4+length]).unwrap();
                        assert_eq!(json["nonce"], NONCE);
                        assert_eq!(json["job_id"], "job_12345678");
                        assert_eq!(json["request_id"], "a".repeat(32));
                        assert_eq!(json["lease_token"], "b".repeat(64));
                        assert_eq!(json["worker_id"], WORKER);
                        assert_eq!(json["token"], "synthetic-token");
                        assert_eq!(json.as_object().unwrap().len(), 6);
                        break;
                    }
                }
            }
            write!(stream, "HTTP/1.1 {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\nLocation: http://127.0.0.1:1/\r\n\r\n", status, body.len()).unwrap();
            let _ = stream.write_all(&body);
        });
        let client = crate::tls::client_builder().no_proxy().redirect(reqwest::redirect::Policy::none())
            .timeout(std::time::Duration::from_secs(4)).build().unwrap();
        let endpoint = reqwest::Url::parse(&format!("http://{address}/")).unwrap();
        let result = stop_request_at(endpoint, client, route, BASE, WORKER, "synthetic-token", NONCE, &report()).await;
        peer.join().unwrap();
        result
    }

    #[test]
    fn bounded_retry_recovers_lost_commit_and_stops_on_conflict() {
        use std::cell::RefCell;
        use std::collections::VecDeque;
        tauri::async_runtime::block_on(async {
            let r = report();
            let body = serde_json::to_vec(&reply(true)).unwrap();
            let steps = RefCell::new(VecDeque::from([
                Ok(StopRecoveryOutcome::Active),
                Err(StopTransportError::Unavailable),
                parse_stop_reply(StopRoute::Recovery, BASE, WORKER, NONCE, &r, &body),
            ]));
            let routes = RefCell::new(Vec::new());
            let delays = RefCell::new(Vec::new());
            let receipt = receipt_with_retry(
                |route| {
                    routes.borrow_mut().push(matches!(route, StopRoute::Report));
                    std::future::ready(steps.borrow_mut().pop_front().unwrap())
                },
                |ms| { delays.borrow_mut().push(ms); std::future::ready(()) },
            ).await.unwrap();
            assert!(receipt.matches_report(&r));
            assert_eq!(*routes.borrow(), [false, true, false]);
            assert_eq!(*delays.borrow(), [1000]);
            assert!(steps.borrow().is_empty());

            for error in [StopTransportError::Http(409), StopTransportError::Http(401),
                StopTransportError::InvalidReply, StopTransportError::Identity,
                StopTransportError::Http(429), StopTransportError::Http(503), StopTransportError::Unavailable] {
                let attempts = RefCell::new(0);
                let waits = RefCell::new(Vec::new());
                let result = receipt_with_retry(
                    |_| { *attempts.borrow_mut() += 1; std::future::ready(Err(error)) },
                    |ms| { waits.borrow_mut().push(ms); std::future::ready(()) },
                ).await;
                assert!(matches!(result, Err(e) if e == error));
                assert_eq!(*attempts.borrow(), if error.retryable() { 3 } else { 1 });
                assert_eq!(*waits.borrow(), if error.retryable() { vec![1000,2000] } else { vec![] });
            }
        });
    }

    #[test]
    fn retry_http_after_lost_commit_response_drains_only_the_persisted_report() {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let peer = std::thread::spawn(move || {
            listener.set_nonblocking(true).unwrap();
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(8);
            let mut nonces = Vec::new();
            for attempt in 0..3 {
                let mut stream = loop {
                    match listener.accept() {
                        Ok((stream, _)) => break stream,
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock
                            && std::time::Instant::now() < deadline => std::thread::sleep(std::time::Duration::from_millis(5)),
                        _ => panic!("missing retry request"),
                    }
                };
                stream.set_read_timeout(Some(std::time::Duration::from_secs(3))).unwrap();
                let mut request = Vec::new();
                let mut buf = [0; 1024];
                let json: Value = loop {
                    let n = stream.read(&mut buf).unwrap();
                    assert!(n > 0);
                    request.extend_from_slice(&buf[..n]);
                    if let Some(end) = request.windows(4).position(|w| w == b"\r\n\r\n") {
                        let headers = String::from_utf8_lossy(&request[..end]);
                        let length: usize = headers.lines().find_map(|line| {
                            let (key, value) = line.split_once(':')?;
                            if key.eq_ignore_ascii_case("content-length") { value.trim().parse().ok() } else { None }
                        }).unwrap();
                        if request.len() >= end + 4 + length {
                            let expected = if attempt == 1 { "/native-stop-report" } else { "/native-stop-recovery" };
                            assert!(headers.starts_with(&format!("POST {expected} ")));
                            break serde_json::from_slice(&request[end+4..end+4+length]).unwrap();
                        }
                    }
                };
                assert_eq!(json["worker_id"], WORKER);
                assert_eq!(json["job_id"], "job_12345678");
                assert_eq!(json["request_id"], "a".repeat(32));
                assert_eq!(json["lease_token"], "b".repeat(64));
                let nonce = json["nonce"].as_str().unwrap().to_owned();
                assert!(!nonces.contains(&nonce));
                nonces.push(nonce.clone());
                if attempt == 1 {
                    // Simulate commit followed by connection loss, before response.
                    drop(stream);
                    continue;
                }
                let mut body = reply(attempt == 2);
                body["nonce"] = serde_json::json!(nonce);
                let body = serde_json::to_vec(&body).unwrap();
                write!(stream, "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len()).unwrap();
                stream.write_all(&body).unwrap();
            }
            nonces
        });
        let (raw, _) = crate::android_native_stop_outbox::test_verified_stop("a", "1");
        tauri::async_runtime::block_on(
            crate::credential_journal::tests::check_http_receipt_drain(raw, |stored| async move {
                let report = crate::android_native_stop_outbox::test_decode_stop(&stored);
                let client = crate::tls::client_builder().no_proxy()
                    .redirect(reqwest::redirect::Policy::none())
                    .timeout(std::time::Duration::from_secs(3)).build().unwrap();
                receipt_with_retry(
                    |route| {
                        let action = match route {
                            StopRoute::Recovery => "native-stop-recovery",
                            StopRoute::Report => "native-stop-report",
                        };
                        let endpoint = reqwest::Url::parse(&format!("http://{address}/{action}")).unwrap();
                        let nonce = random_nonce().unwrap();
                        let client = client.clone();
                        let report = &report;
                        async move {
                            stop_request_at(endpoint, client, route, BASE, WORKER, "synthetic-token",
                                &nonce, report).await
                        }
                    },
                    |_| std::future::ready(()),
                ).await.unwrap()
            }),
        );
        assert_eq!(peer.join().unwrap().len(), 3);
    }

    #[test]
    fn http_transport_checks_status_and_original_bytes() {
        tauri::async_runtime::block_on(async {
            let receipt = serde_json::to_vec(&reply(true)).unwrap();
            let active = serde_json::to_vec(&reply(false)).unwrap();
            assert!(matches!(local_reply("200 OK", active.clone(), StopRoute::Recovery).await, Ok(StopRecoveryOutcome::Active)));
            assert!(matches!(local_reply("200 OK", receipt.clone(), StopRoute::Recovery).await, Ok(StopRecoveryOutcome::Received(_))));
            assert!(matches!(local_reply("200 OK", receipt.clone(), StopRoute::Report).await, Ok(StopRecoveryOutcome::Received(_))));
            assert!(matches!(local_reply("200 OK", active, StopRoute::Report).await, Err(StopTransportError::InvalidReply)));
            for (status, code) in [("201 Created",201),("302 Found",302),("401 Unauthorized",401),("409 Conflict",409),("429 Too Many Requests",429),("503 Service Unavailable",503)] {
                assert!(matches!(local_reply(status, receipt.clone(), StopRoute::Report).await, Err(StopTransportError::Http(n)) if n == code));
            }
            assert!(matches!(local_reply("200 OK", vec![b' ';4097], StopRoute::Report).await, Err(StopTransportError::InvalidReply)));
            assert!(matches!(local_reply("200 OK", b"not-json".to_vec(), StopRoute::Recovery).await, Err(StopTransportError::InvalidReply)));
        });
    }
}

// Native-only transport; the credential is never supplied by the WebView.
#[cfg(target_os = "android")]
pub(crate) async fn fetch_resource_reservation(
    base: &str, worker_id: &str,
    expected: Option<&crate::android_model_lifecycle::ResourceReservation>,
) -> Result<Option<crate::android_model_lifecycle::ResourceReservation>, String> {
    use crate::android_model_lifecycle::ResourceReservation;
    if !valid_worker_id(worker_id) {
        return Err("Invalid resource worker identity".into());
    }
    let _credential_use = crate::credential_use_permit()?;
    let token = crate::token_entry()?.get_password(base, worker_id)?;
    let nonce = random_nonce()?;
    let mut payload = serde_json::json!({"worker_id": worker_id, "token": token, "nonce": nonce});
    let action = if let Some(hold) = expected {
        payload["reservation_id"] = serde_json::json!(hold.id());
        payload["purpose"] = serde_json::json!(hold.purpose());
        "resource-validate"
    } else { "resource-poll" };
    let response = update_http_client()?.post(coordinator_endpoint(base, action)?)
        .json(&payload).send().await.map_err(|_| "Resource transport unavailable")?;
    if !response.status().is_success() {
        return Err("Resource authorization denied".into());
    }
    let body: Value = crate::bounded_json_response(response, 8192).await
        .map_err(|_| "Invalid resource response")?;
    if crate::token_entry()?.get_password(base, worker_id)? != token {
        return Err("Resource credential changed".into());
    }
    let now = system_unix_ms()?;
    let hold = ResourceReservation::parse(&body, worker_id, &nonce, now)?;
    if let Some(previous) = expected {
        if !hold.as_ref().is_some_and(|current| previous.same_binding(current)) {
            return Err("Resource reservation changed".into());
        }
    }
    Ok(hold)
}

/// #830: phone-initiated preparation. Native-only; the token never reaches JS.
/// Returns the verified coordinator envelope and the nonce it must echo.
#[cfg(target_os = "android")]
const PREPARATION_CONFLICT: &str =
    "Arena odmówiła: Worker zajęty, model niedopuszczony albo rezerwacja nieaktualna";

#[cfg(target_os = "android")]
pub(crate) async fn post_preparation(
    base: &str, worker_id: &str, action: &str, extra: serde_json::Map<String, Value>, limit: usize,
) -> Result<(Value, String), String> {
    if !valid_worker_id(worker_id)
        || !matches!(action, "resource-models" | "resource-request" | "resource-complete"
            | "resource-challenge" | "resource-prove"
            | "command-poll" | "command-result" | "push-register" | "sleep-diary" | "limit-poll" | "limit-result") {
        return Err("Invalid preparation request".into());
    }
    let _credential_use = crate::credential_use_permit()?;
    let token = crate::token_entry()?.get_password(base, worker_id)?;
    let nonce = random_nonce()?;
    let mut payload = serde_json::json!({"worker_id": worker_id, "token": token, "nonce": nonce});
    for (key, value) in extra { payload[key] = value; }
    let response = update_http_client()?.post(coordinator_endpoint(base, action)?)
        .json(&payload).send().await.map_err(|_| "Brak połączenia z Areną")?;
    let status = response.status();
    if !status.is_success() {
        return Err(match status.as_u16() {
            401 => "Arena nie przyjęła tokenu Workera".into(),
            409 => PREPARATION_CONFLICT.into(),
            429 => "Za dużo prób, spróbuj za minutę".into(),
            503 => "API telefonu w Arenie jest wyłączone".into(),
            _ => "Arena odrzuciła żądanie".into(),
        });
    }
    let body: Value = crate::bounded_json_response(response, limit).await
        .map_err(|_| "Nieprawidłowa odpowiedź Areny")?;
    if crate::token_entry()?.get_password(base, worker_id)? != token {
        return Err("Token Workera zmienił się w trakcie".into());
    }
    if !preparation_envelope_ok(&body, worker_id, &nonce) {
        return Err("Nieprawidłowa odpowiedź Areny".into());
    }
    Ok((body, nonce))
}

#[cfg(any(target_os = "android", test))]
fn preparation_envelope_ok(body: &Value, worker_id: &str, nonce: &str) -> bool {
    body["authenticated"].as_bool() == Some(true)
        && body["source"].as_str() == Some("coordinator")
        && body["worker_id"].as_str() == Some(worker_id)
        && body["nonce"].as_str() == Some(nonce)
}

/// Exactly one known command, or none; anything else is refused.
#[cfg(any(target_os = "android", test))]
fn sanitize_panel_command(body: &Value) -> Result<Value, String> {
    match body["state"].as_str() {
        Some("none" | "disabled") => Ok(serde_json::json!({"state": "none"})),
        Some("command") => {
            let id = body["command_id"].as_str().filter(|id| valid_command_id(id));
            let kind = body["kind"].as_str()
                .filter(|kind| matches!(*kind, "connect" | "start" | "stop" | "download" | "remove" | "update"
                    | "compare" | "compare_pause" | "nord_download" | "nord_remove"
                    | "monitoring_on" | "monitoring_off" | "speed" | "speed_stop" | "compare_model" | "open"));
            let unknown = || "Nieznane polecenie z panelu".to_string();
            let (Some(id), Some(kind)) = (id, kind) else { return Err(unknown()) };
            let mut command = serde_json::json!({"state": "command", "command_id": id, "kind": kind});
            // A model command names a model only by admitted ids or by a cached digest.
            if kind == "download" {
                for field in ["model_id", "version_id"] {
                    command[field] = body[field].as_u64().filter(|value| *value > 0).ok_or_else(unknown)?.into();
                }
            } else if kind == "remove" || kind == "compare_model" {
                command["sha256"] = body["sha256"].as_str()
                    .filter(|digest| crate::android_model_cache::valid_digest(digest)).ok_or_else(unknown)?.into();
            }
            Ok(command)
        }
        _ => Err("Nieprawidłowa odpowiedź Areny".into()),
    }
}

/// The comparison report is left out rather than let the poll outgrow the
/// Arena's 2048-byte limit: the worker id, token and nonce need the rest.
#[cfg(any(target_os = "android", test))]
fn panel_poll_fields(allowed: bool, cached: Vec<String>, comparison: Option<Value>, speed: Option<Value>,
    llama_enabled: Option<bool>) -> serde_json::Map<String, Value> {
    let mut extra = serde_json::Map::new();
    extra.insert("allowed".into(), serde_json::json!(allowed));
    extra.insert("cached".into(), serde_json::json!(cached));
    // #1112: with llama.cpp off the Arena prepares no GGUF on this phone.
    if let Some(on) = llama_enabled { extra.insert("llama_enabled".into(), serde_json::json!(on)); }
    // The speed report is small and goes first; a long comparison is left out instead.
    for (name, report) in [("speed", speed), ("comparison", comparison)] {
        let Some(report) = report else { continue };
        let used = Value::Object(extra.clone()).to_string().len() + report.to_string().len();
        if used <= 1800 { extra.insert(name.into(), report); }
    }
    extra
}

#[cfg(any(target_os = "android", test))]
fn valid_command_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

#[cfg(target_os = "android")]
pub(crate) async fn poll_panel_command(
    base: &str, worker_id: &str, allowed: bool, cached: Vec<String>, comparison: Option<Value>,
    speed: Option<Value>, llama_enabled: Option<bool>,
) -> Result<Value, String> {
    let extra = panel_poll_fields(allowed, cached, comparison, speed, llama_enabled);
    let (body, _) = post_preparation(base, worker_id, "command-poll", extra, 2048).await?;
    let command = sanitize_panel_command(&body)?;
    crate::android_panel_models::remember(&command);
    Ok(command)
}

/// Rows of the sleep diary (#1083); Ok once the Arena keeps them or wants none.
#[cfg(target_os = "android")]
pub(crate) async fn send_sleep_diary(base: &str, worker_id: &str, entries: Value) -> Result<(), String> {
    let mut extra = serde_json::Map::new();
    extra.insert("entries".into(), entries);
    let (body, _) = post_preparation(base, worker_id, "sleep-diary", extra, 2048).await?;
    match body["state"].as_str() {
        Some("recorded" | "disabled") => Ok(()),
        _ => Err("Nieprawidłowa odpowiedź Areny".into()),
    }
}

/// #912: limits suggested in the panel, or none. Only the person at the phone applies them.
#[cfg(any(target_os = "android", all(test, unix)))]
fn sanitize_limit_proposal(body: &Value) -> Result<Value, String> {
    match body["state"].as_str() {
        Some("none") => Ok(serde_json::json!({"state": "none"})),
        Some("proposal") => {
            let id = body["proposal_id"].as_str().filter(|id| valid_command_id(id))
                .ok_or("Nieprawidłowa propozycja limitów")?;
            let limits = crate::android_resource_preferences::checked_proposal(&body["limits"])?;
            Ok(serde_json::json!({"state": "proposal", "proposal_id": id, "limits": limits}))
        }
        _ => Err("Nieprawidłowa odpowiedź Areny".into()),
    }
}

#[cfg(target_os = "android")]
pub(crate) async fn poll_limit_proposal(base: &str, worker_id: &str) -> Result<Value, String> {
    let (body, _) = post_preparation(base, worker_id, "limit-poll", Default::default(), 4096).await?;
    sanitize_limit_proposal(&body)
}

#[cfg(target_os = "android")]
pub(crate) async fn report_limit_proposal(
    base: &str, worker_id: &str, proposal_id: &str, applied: bool,
) -> Result<(), String> {
    if !valid_command_id(proposal_id) {
        return Err("Nieprawidłowa propozycja limitów".into());
    }
    let mut extra = serde_json::Map::new();
    extra.insert("proposal_id".into(), serde_json::json!(proposal_id));
    extra.insert("outcome".into(), serde_json::json!(if applied { "applied" } else { "rejected" }));
    let (body, _) = post_preparation(base, worker_id, "limit-result", extra, 2048).await?;
    match body["state"].as_str() {
        Some("recorded") => Ok(()),
        _ => Err("Nieprawidłowa odpowiedź Areny".into()),
    }
}

#[cfg(all(test, unix))]
#[test]
fn limit_proposal_reaches_the_page_only_when_valid() {
    let id = "a".repeat(32);
    let limits = serde_json::json!({"max_threads": {"state": "configured", "value": 4}});
    let body = serde_json::json!({"state": "proposal", "proposal_id": id, "limits": limits, "token": "x"});
    assert_eq!(sanitize_limit_proposal(&body).unwrap(),
        serde_json::json!({"state": "proposal", "proposal_id": id, "limits": limits}));
    assert_eq!(sanitize_limit_proposal(&serde_json::json!({"state": "none"})).unwrap()["state"], "none");
    for (field, value) in [("proposal_id", serde_json::json!("../x")), ("limits", serde_json::json!({})),
                           ("limits", serde_json::json!({"cpu": {"state": "not_configured"}})),
                           ("state", serde_json::json!("apply"))] {
        let mut bad = body.clone();
        bad[field] = value;
        assert!(sanitize_limit_proposal(&bad).is_err());
    }
}

/// `None` means done; otherwise a refusal from the Arena's closed list. `install`
/// asks the Arena to confirm that this phone is idle for the ordered update.
#[cfg(target_os = "android")]
pub(crate) async fn report_panel_command(
    base: &str, worker_id: &str, command_id: &str, reason: Option<String>, detail: Option<String>, install: bool,
) -> Result<(), String> {
    if !valid_command_id(command_id) {
        return Err("Nieprawidłowe polecenie".into());
    }
    let mut extra = serde_json::Map::new();
    extra.insert("command_id".into(), serde_json::json!(command_id));
    extra.insert("outcome".into(), serde_json::json!(if reason.is_some() { "refused" } else { "done" }));
    // The Arena accepts one printable line of at most 200 characters, only with a refusal.
    if let Some(detail) = detail.filter(|_| reason.is_some()) {
        let line: String = detail.chars().filter(|c| !c.is_control()).take(200).collect();
        if !line.is_empty() {
            extra.insert("detail".into(), serde_json::json!(line));
        }
    }
    let install = install && reason.is_none();
    if install { extra.insert("install".into(), serde_json::json!(true)); }
    extra.insert("reason".into(), serde_json::json!(reason));
    let (body, _) = post_preparation(base, worker_id, "command-result", extra, 2048).await?;
    if install && body["state"].as_str() != Some("recorded") {
        return Err("Arena nie zgodziła się na instalację, powód jest w panelu".into());
    }
    Ok(())
}

/// project_id, app_id, api_key, sender_id; `None` when the Arena sends no notifications.
#[cfg(any(target_os = "android", test))]
fn sanitize_push_config(body: &Value) -> Result<Option<[String; 4]>, String> {
    match body["state"].as_str() {
        Some("disabled") => Ok(None),
        Some("config") => {
            let field = |name: &str| body[name].as_str()
                .filter(|v| (1..=200).contains(&v.len())
                    && v.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b':' | b'-' | b'_')))
                .map(str::to_owned).ok_or("Nieprawidłowa konfiguracja powiadomień");
            Ok(Some([field("project_id")?, field("app_id")?, field("api_key")?, field("sender_id")?]))
        }
        _ => Err("Nieprawidłowa odpowiedź Areny".into()),
    }
}

/// Returns whether the Arena can now wake this phone with a notification.
#[cfg(target_os = "android")]
pub(crate) async fn register_panel_push(base: &str, worker_id: &str, ask: bool) -> Result<bool, String> {
    let package = crate::android_push::package_name()?;
    let request = |token: Option<String>| {
        let mut extra = serde_json::Map::new();
        extra.insert("package_name".into(), serde_json::json!(package));
        extra.insert("push_token".into(), serde_json::json!(token));
        extra
    };
    let (body, _) = post_preparation(base, worker_id, "push-register", request(None), 2048).await?;
    let Some(config) = sanitize_push_config(&body)? else { return Ok(false) };
    if ask { crate::android_push::request_notifications()?; }
    let token = tauri::async_runtime::spawn_blocking(move || crate::android_push::token(&config))
        .await.map_err(|_| "Nie udało się włączyć powiadomień")??;
    let (body, _) = post_preparation(base, worker_id, "push-register", request(Some(token)), 2048).await?;
    Ok(body["state"].as_str() == Some("registered"))
}

#[cfg(test)]
#[test]
fn push_config_is_checked_before_use() {
    let good = serde_json::json!({"state": "config", "project_id": "arena-1", "app_id": "1:2:android:3",
        "api_key": "key_x-1", "sender_id": "2"});
    assert_eq!(sanitize_push_config(&good).unwrap().unwrap()[1], "1:2:android:3");
    assert!(sanitize_push_config(&serde_json::json!({"state": "disabled"})).unwrap().is_none());
    for (key, value) in [("api_key", serde_json::json!("a b")), ("app_id", serde_json::json!("")),
                         ("sender_id", serde_json::json!(5)), ("state", serde_json::json!("other"))] {
        let mut bad = good.clone();
        bad[key] = value;
        assert!(sanitize_push_config(&bad).is_err());
    }
}

#[cfg(test)]
#[test]
fn comparison_report_never_pushes_the_poll_over_the_limit() {
    let digests = |n: usize| vec!["a".repeat(64); n];
    let row = serde_json::json!(["llama-0123456789abcdef", 200, 200, 200, 200, 200, 1000.0, 1000.0, 99999.9]);
    let report = serde_json::json!({"live": ["llama-0123456789abcdef", 200], "runs": vec![row; 6]});
    // Six full rows and a full model cache still fit; worker id (96), token (43),
    // nonce and keys add under 240 bytes to the Arena's 2048.
    for models in 0..=16 {
        let fields = panel_poll_fields(true, digests(models), Some(report.clone()), None, Some(false));
        assert!(fields.contains_key("comparison"));
        assert_eq!(fields["llama_enabled"], false);
        assert!(Value::Object(fields).to_string().len() <= 1800);
    }
    let huge = serde_json::json!({"live": null, "runs": vec!["a".repeat(100); 20]});
    assert!(!panel_poll_fields(true, digests(16), Some(huge), None, None).contains_key("comparison"));
    assert!(!panel_poll_fields(true, digests(0), None, None, None).contains_key("llama_enabled"));
}

#[cfg(test)]
#[test]
fn panel_commands_are_a_closed_list() {
    let id = "a".repeat(32);
    let ok = serde_json::json!({"state": "command", "command_id": id, "kind": "start", "token": "x"});
    assert_eq!(sanitize_panel_command(&ok).unwrap(),
        serde_json::json!({"state": "command", "command_id": id, "kind": "start"}));
    for kind in ["monitoring_on", "monitoring_off"] {
        let body = serde_json::json!({"state": "command", "command_id": id, "kind": kind, "limits": 1});
        assert_eq!(sanitize_panel_command(&body).unwrap(),
            serde_json::json!({"state": "command", "command_id": id, "kind": kind}));
    }
    assert_eq!(sanitize_panel_command(&serde_json::json!({"state": "disabled"})).unwrap()["state"], "none");
    for bad in [serde_json::json!({"state": "command", "command_id": id, "kind": "delete"}),
                serde_json::json!({"state": "command", "command_id": "../x", "kind": "stop"}),
                serde_json::json!({})] {
        assert!(sanitize_panel_command(&bad).is_err());
    }
}

/// Only fields the WebView may show; never the token or reservation id.
#[cfg(any(target_os = "android", test))]
pub(crate) fn sanitize_preparation_models(body: &Value) -> Result<Value, String> {
    if body["state"].as_str() != Some("models") {
        return Err("Nieprawidłowa lista modeli".into());
    }
    let list = body["models"].as_array().ok_or("Nieprawidłowa lista modeli")?;
    let mut models = Vec::new();
    for item in list.iter().take(20) {
        let (Some(model_id), Some(version_id), Some(size)) = (
            item["model_id"].as_u64(), item["version_id"].as_u64(), item["size_bytes"].as_u64(),
        ) else { continue };
        let sha = item["sha256"].as_str().unwrap_or("");
        if model_id == 0 || version_id == 0 || !crate::android_model_cache::valid_digest(sha) {
            continue;
        }
        let text = |key: &str| item[key].as_str().unwrap_or("").chars().take(120).collect::<String>();
        models.push(serde_json::json!({
            "model_id": model_id, "version_id": version_id, "name": text("name"),
            "file": text("source_path"), "size_bytes": size, "sha256": sha, "license": text("license"),
        }));
    }
    Ok(serde_json::json!({"models": models,
        "max_size_bytes": body["max_size_bytes"].as_u64().unwrap_or(0)}))
}

#[cfg(target_os = "android")]
pub(crate) async fn list_preparation_models(base: &str, worker_id: &str) -> Result<Value, String> {
    let (body, _) = post_preparation(base, worker_id, "resource-models", Default::default(), 64 * 1024).await?;
    sanitize_preparation_models(&body)
}

/// Ask the coordinator for a prepare_gguf hold; parsed like resource-poll.
#[cfg(target_os = "android")]
pub(crate) async fn request_preparation(
    base: &str, worker_id: &str, model_id: u64, version_id: u64,
) -> Result<crate::android_model_lifecycle::ResourceReservation, String> {
    use crate::android_model_lifecycle::ResourceReservation;
    if model_id == 0 || version_id == 0 {
        return Err("Nieprawidłowy model".into());
    }
    let mut extra = serde_json::Map::new();
    extra.insert("model_id".into(), serde_json::json!(model_id));
    extra.insert("version_id".into(), serde_json::json!(version_id));
    let (body, nonce) = match post_preparation(base, worker_id, "resource-request", extra, 8192).await {
        // #853: the Arena may only be missing proof that this phone is idle.
        Err(refused) if refused == PREPARATION_CONFLICT => crate::android_preparation_proof::request_with_proof(
            base, worker_id, model_id, version_id, refused).await?,
        reply => reply?,
    };
    let hold = ResourceReservation::parse(&body, worker_id, &nonce, system_unix_ms()?)?
        .ok_or("Arena nie utworzyła rezerwacji")?;
    if hold.purpose() != "prepare_gguf" {
        return Err("Nieprawidłowa rezerwacja".into());
    }
    Ok(hold)
}

/// Report the outcome of the phone's own preparation (prepared needs the
/// verified local digest and size; failed carries none).
#[cfg(target_os = "android")]
pub(crate) async fn complete_preparation(
    base: &str, worker_id: &str, reservation_id: &str, prepared: Option<(&str, u64)>,
) -> Result<(), String> {
    if !crate::android_model_cache::valid_digest(reservation_id) {
        return Err("Nieprawidłowa rezerwacja".into());
    }
    let mut extra = serde_json::Map::new();
    extra.insert("reservation_id".into(), serde_json::json!(reservation_id));
    match prepared {
        Some((sha, size)) => {
            extra.insert("outcome".into(), serde_json::json!("prepared"));
            extra.insert("sha256".into(), serde_json::json!(sha));
            extra.insert("size_bytes".into(), serde_json::json!(size));
        }
        None => {
            extra.insert("outcome".into(), serde_json::json!("failed"));
            extra.insert("sha256".into(), Value::Null);
            extra.insert("size_bytes".into(), Value::Null);
        }
    }
    let (body, _) = post_preparation(base, worker_id, "resource-complete", extra, 4096).await?;
    if body["state"].as_str() != Some("released") {
        return Err("Arena nie zwolniła rezerwacji".into());
    }
    Ok(())
}

#[cfg(test)]
#[test]
fn preparation_models_are_sanitized_and_bounded() {
    let digest = "a".repeat(64);
    let body = serde_json::json!({"authenticated": true, "source": "coordinator", "worker_id": "android_test_01",
        "nonce": "n", "state": "models", "max_size_bytes": 3_221_225_472u64, "models": [
        {"model_id": 1, "version_id": 2, "name": "Mały", "source_path": "m.gguf", "sha256": digest,
         "size_bytes": 1234, "license": "mit", "token": "secret"},
        {"model_id": 0, "version_id": 2, "sha256": digest, "size_bytes": 1},
        {"model_id": 3, "version_id": 4, "sha256": "zz", "size_bytes": 1}]});
    assert!(preparation_envelope_ok(&body, "android_test_01", "n"));
    assert!(!preparation_envelope_ok(&body, "android_test_01", "other"));
    let out = sanitize_preparation_models(&body).unwrap();
    assert_eq!(out["models"].as_array().unwrap().len(), 1);
    assert_eq!(out["models"][0]["file"], "m.gguf");
    assert!(out["models"][0].get("token").is_none());
    assert_eq!(out["max_size_bytes"], 3_221_225_472u64);
    assert!(sanitize_preparation_models(&serde_json::json!({"state": "x"})).is_err());
}

#[cfg(test)]
#[test]
fn assigned_model_source_requires_exact_admission_identity() {
    let digest = "a".repeat(64);
    let nonce = "b".repeat(32);
    let body = serde_json::json!({
        "authenticated": true, "source": "coordinator",
        "worker_id": "worker-test", "nonce": nonce,
        "state": "approved_metadata_only",
        "model": {"model_id": 11, "version_id": 22, "decision_id": 33,
            "sha256": digest, "size_bytes": 4096,
            "source_url": format!("https://huggingface.co/a/b/resolve/{}/m.gguf", "1".repeat(40))}
    });
    let verify = |v: &serde_json::Value| verify_assigned_model_source_reply(v, "worker-test", &nonce, &digest);
    let approved = verify(&body).unwrap();
    assert_eq!((approved.model_id, approved.version_id, approved.decision_id), (11, 22, 33));
    for field in ["model_id", "version_id", "decision_id"] {
        let mut missing = body.clone();
        missing["model"].as_object_mut().unwrap().remove(field);
        assert!(verify(&missing).is_err());
        for value in [serde_json::json!(0), serde_json::json!(-1), serde_json::json!("33"), serde_json::Value::Null] {
            let mut bad = body.clone();
            bad["model"][field] = value;
            assert!(verify(&bad).is_err());
        }
    }
}

#[cfg(test)]
#[test]
fn panel_command_endpoints_are_reachable() {
    for action in ["command-poll", "command-result", "push-register", "sleep-diary", "limit-poll", "limit-result"] {
        let url = coordinator_endpoint("https://arena.example", action).unwrap();
        assert_eq!(url.path(), format!("/api/remote-workers/{action}"));
    }
}
