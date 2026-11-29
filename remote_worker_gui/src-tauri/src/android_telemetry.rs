//! Bound Android telemetry transport with a one-report durable outbox.
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Stream {
    Profile,
    Resources,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Report {
    consent_epoch: String,
    stream_kind: Stream,
    sequence: u64,
    sample_id: String,
    observed_at_ms: u64,
    payload: Value,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    format: u8,
    origin: String,
    worker_id: String,
    enabled: bool,
    pending_revocation: bool,
    epoch: Option<String>,
    last_sequence: u64,
    profile_delivered: bool,
    resource_delivered: Option<String>,
    pending: Option<Report>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConsentReply {
    schema_version: u8,
    worker_id: String,
    nonce: String,
    enabled: bool,
    consent_epoch: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReportReply {
    schema_version: u8,
    worker_id: String,
    nonce: String,
    consent_epoch: String,
    stream_kind: Stream,
    sequence: u64,
    sample_id: String,
    received_at_ms: u64,
}

fn valid_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn consent_matches(reply: &ConsentReply, worker_id: &str, nonce: &str) -> bool {
    reply.schema_version == 1
        && reply.worker_id == worker_id
        && reply.nonce == nonce
        && reply
            .consent_epoch
            .as_deref()
            .map(valid_id)
            .unwrap_or(!reply.enabled)
}

fn report_matches(reply: &ReportReply, report: &Report, worker_id: &str, nonce: &str) -> bool {
    reply.schema_version == 1
        && reply.worker_id == worker_id
        && reply.nonce == nonce
        && reply.consent_epoch == report.consent_epoch
        && reply.stream_kind == report.stream_kind
        && reply.sequence == report.sequence
        && reply.sample_id == report.sample_id
        && reply.received_at_ms > 0
}

impl State {
    fn new(origin: &str, worker_id: &str) -> Self {
        Self {
            format: 1,
            origin: origin.to_owned(),
            worker_id: worker_id.to_owned(),
            enabled: false,
            pending_revocation: false,
            epoch: None,
            last_sequence: 0,
            profile_delivered: false,
            resource_delivered: None,
            pending: None,
        }
    }

    fn begin_report(
        &mut self,
        stream_kind: Stream,
        sample_id: String,
        observed_at_ms: u64,
        payload: Value,
    ) -> Result<(), String> {
        if !self.enabled || self.pending.is_some() || !valid_id(&sample_id) || observed_at_ms == 0 {
            return Err("Stan raportu telemetrii jest niejednoznaczny".into());
        }
        let epoch = self
            .epoch
            .as_ref()
            .filter(|value| valid_id(value))
            .ok_or("Brak bieżącej zgody na telemetrię")?;
        let sequence = self
            .last_sequence
            .checked_add(1)
            .filter(|n| *n <= i64::MAX as u64)
            .ok_or("Wyczerpano numerację raportów telemetrii")?;
        self.pending = Some(Report {
            consent_epoch: epoch.clone(),
            stream_kind,
            sequence,
            sample_id,
            observed_at_ms,
            payload,
        });
        self.last_sequence = sequence;
        Ok(())
    }

    fn finish_report(&mut self) {
        if let Some(report) = self.pending.take() {
            match report.stream_kind {
                Stream::Profile => self.profile_delivered = true,
                Stream::Resources => self.resource_delivered = Some(report.sample_id),
            }
        }
    }
}

#[cfg(target_os = "android")]
mod platform {
    use super::*;
    use crate::{
        android_update_coordinator::{random_nonce, system_unix_ms},
        credential_vault::coordinator_url,
    };
    use reqwest::{StatusCode, Url};
    use serde::de::DeserializeOwned;
    use serde_json::json;
    use std::{
        fs::{self, File, OpenOptions},
        io::{Read, Write},
        os::unix::fs::OpenOptionsExt,
        path::{Path, PathBuf},
        sync::atomic::{AtomicBool, AtomicU64, Ordering},
        time::Duration,
    };

    const MAX_STATE: u64 = 8192;
    const MAX_OBSERVATION_AGE_MS: u64 = 24 * 60 * 60 * 1000;
    const STATE_ERROR: &str = "Trwały stan telemetrii jest niedostępny";
    static OPERATION: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
    static CONTROL: AtomicU64 = AtomicU64::new(0);
    static UNCERTAIN: AtomicBool = AtomicBool::new(false);

    fn stopped() -> bool {
        CONTROL.load(Ordering::Acquire) & 1 != 0
    }

    fn require_certain() -> Result<(), String> {
        if UNCERTAIN.load(Ordering::Acquire) {
            return Err(STATE_ERROR.into());
        }
        Ok(())
    }

    struct Connection<'a> {
        base: Url,
        worker_id: &'a str,
        token: String,
        client: reqwest::Client,
    }

    impl<'a> Connection<'a> {
        fn new(server: &str, worker_id: &'a str) -> Result<Self, String> {
            let base = coordinator_url(server)?;
            let token = crate::token_entry()?.get_password(server, worker_id)?;
            let client = reqwest::Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .timeout(Duration::from_secs(6))
                .build()
                .map_err(|_| "Nie można utworzyć połączenia HTTPS")?;
            Ok(Self {
                base,
                worker_id,
                token,
                client,
            })
        }

        async fn post<T: DeserializeOwned>(
            &self,
            action: &str,
            fields: &Value,
            report: bool,
        ) -> Result<(String, T), String> {
            let endpoint = self
                .base
                .join(action)
                .map_err(|_| "Nieprawidłowa ścieżka telemetrii")?;
            for delay in [0, 250, 1000] {
                if delay > 0 {
                    tokio::time::sleep(Duration::from_millis(delay)).await;
                }
                if report && (stopped() || !crate::android_resource_snapshot::foreground_now()?) {
                    return Err("Udostępnianie telemetrii wstrzymane".into());
                }
                let nonce = random_nonce()?;
                let mut request = fields.clone();
                let body = request
                    .as_object_mut()
                    .ok_or("Nieprawidłowa treść raportu")?;
                body.insert("schema_version".into(), json!(1));
                body.insert("worker_id".into(), json!(self.worker_id));
                body.insert("token".into(), json!(self.token));
                body.insert("nonce".into(), json!(nonce));
                let raw =
                    serde_json::to_vec(&request).map_err(|_| "Nieprawidłowa treść raportu")?;
                if raw.len() > 2048 {
                    return Err("Raport przekracza limit rozmiaru".into());
                }
                match self
                    .client
                    .post(endpoint.clone())
                    .header("Content-Type", "application/json")
                    .body(raw)
                    .send()
                    .await
                {
                    Ok(response) if response.status() == StatusCode::OK => {
                        let reply = crate::bounded_json_response(response, 2048).await?;
                        return Ok((nonce, reply));
                    }
                    Ok(response)
                        if response.status() == StatusCode::TOO_MANY_REQUESTS
                            || response.status().is_server_error() =>
                    {
                        continue
                    }
                    Err(_) => continue,
                    _ => return Err("Arena odrzuciła telemetrię lub zgodę".into()),
                }
            }
            Err("Arena nie potwierdziła telemetrii".into())
        }

        async fn consent(&self, request: Value) -> Result<ConsentReply, String> {
            let (nonce, reply) = self
                .post("api/remote-workers/telemetry-consent", &request, false)
                .await?;
            if !consent_matches(&reply, self.worker_id, &nonce) {
                return Err("Niezgodne potwierdzenie zgody na telemetrię".into());
            }
            Ok(reply)
        }

        async fn send(&self, report: &Report) -> Result<(), String> {
            let fields =
                serde_json::to_value(report).map_err(|_| "Nieprawidłowy raport telemetrii")?;
            let (nonce, reply) = self
                .post("api/remote-workers/telemetry-report", &fields, true)
                .await?;
            if !report_matches(&reply, report, self.worker_id, &nonce) {
                return Err("Niezgodne potwierdzenie raportu telemetrii".into());
            }
            Ok(())
        }
    }

    fn state_file() -> Result<PathBuf, String> {
        Ok(crate::android_worker_token_store::journal_root()?.join("worker-telemetry-v1.json"))
    }

    fn read(path: &Path, origin: &str, worker_id: &str) -> Result<State, String> {
        let file = match File::open(path) {
            Ok(file) => file,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                return Ok(State::new(origin, worker_id))
            }
            Err(_) => return Err(STATE_ERROR.into()),
        };
        let mut bytes = Vec::new();
        file.take(MAX_STATE + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| STATE_ERROR)?;
        let state = serde_json::from_slice::<State>(&bytes).map_err(|_| STATE_ERROR)?;
        if bytes.len() as u64 > MAX_STATE
            || state.format != 1
            || (state.enabled && (state.pending_revocation || !state.epoch.as_deref().is_some_and(valid_id)))
            || state.pending.as_ref().is_some_and(|report| {
                !state.enabled || Some(&report.consent_epoch) != state.epoch.as_ref()
                    || report.sequence != state.last_sequence || !valid_id(&report.sample_id)
            })
        {
            return Err(STATE_ERROR.into());
        }
        if state.origin != origin || state.worker_id != worker_id {
            if !state.enabled && !state.pending_revocation {
                return Ok(State::new(origin, worker_id));
            }
            return Err(
                "Trwały stan telemetrii należy do innego powiązania Workera lub jest uszkodzony"
                    .into(),
            );
        }
        Ok(state)
    }

    fn write(path: &Path, state: &State) -> Result<(), String> {
        let result = write_state(path, state);
        if result.is_err() {
            UNCERTAIN.store(true, Ordering::Release);
        }
        result
    }

    fn write_state(path: &Path, state: &State) -> Result<(), String> {
        let parent = path.parent().ok_or(STATE_ERROR)?;
        let bytes = serde_json::to_vec(state).map_err(|_| STATE_ERROR)?;
        if bytes.len() as u64 > MAX_STATE {
            return Err(STATE_ERROR.into());
        }
        let staged = path.with_extension("next");
        match fs::remove_file(&staged) {
            Ok(()) => (),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => (),
            Err(_) => return Err(STATE_ERROR.into()),
        }
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&staged)
            .map_err(|_| STATE_ERROR)?;
        file.write_all(&bytes)
            .and_then(|()| file.sync_all())
            .map_err(|_| STATE_ERROR)?;
        fs::rename(&staged, path).map_err(|_| STATE_ERROR)?;
        File::open(parent)
            .and_then(|dir| dir.sync_all())
            .map_err(|_| STATE_ERROR)?;
        Ok(())
    }

    async fn revoke(
        path: &Path,
        state: &mut State,
        connection: &Connection<'_>,
    ) -> Result<(), String> {
        let result = connection
            .consent(json!({"action": "disable", "purge": false}))
            .await?;
        if result.enabled {
            return Err("Arena nie potwierdziła wyłączenia zgody".into());
        }
        *state = State::new(&state.origin, &state.worker_id);
        write(path, state)
    }

    pub(crate) async fn set_sharing(
        server: String,
        worker_id: String,
        enabled: bool,
    ) -> Result<bool, String> {
        let control = CONTROL.load(Ordering::Acquire);
        if !enabled {
            let _ = CONTROL.fetch_update(Ordering::AcqRel, Ordering::Acquire, |value| {
                Some(value.wrapping_add(2) | 1)
            });
        }
        let _operation = OPERATION.lock().await;
        require_certain()?;
        let origin = coordinator_url(&server)?.origin().ascii_serialization();
        let path = state_file()?;
        let mut state = read(&path, &origin, &worker_id)?;
        if !enabled {
            state.enabled = false;
            state.pending_revocation = true;
            state.pending = None;
            write(&path, &state)?;
        }
        let _credential_use = crate::credential_use_permit()?;
        let connection = Connection::new(&server, &worker_id)?;
        if state.pending_revocation {
            revoke(&path, &mut state, &connection).await?;
        }
        if !enabled {
            return Ok(false);
        }
        let observed = connection.consent(json!({"action": "read"})).await?;
        if observed.enabled && (!state.enabled || state.epoch != observed.consent_epoch) {
            return Err(
                "Najpierw wyłącz raportowanie w Arenie, aby uzgodnić trwałą numerację".into(),
            );
        }
        if !observed.enabled {
            let granted = connection
                .consent(json!({"action": "enable", "expected_epoch": observed.consent_epoch}))
                .await?;
            if !granted.enabled {
                return Err("Arena nie potwierdziła włączenia zgody".into());
            }
            state = State::new(&origin, &worker_id);
            state.enabled = true;
            state.epoch = granted.consent_epoch;
            write(&path, &state)?;
        }
        Ok(CONTROL
            .compare_exchange(control, control & !1, Ordering::AcqRel, Ordering::Acquire)
            .is_ok())
    }

    pub(crate) async fn sync(
        server: String,
        worker_id: String,
        foreground: bool,
    ) -> Result<bool, String> {
        if !foreground {
            return Ok(false);
        }
        let _operation = OPERATION.lock().await;
        require_certain()?;
        if !crate::android_resource_snapshot::foreground_now()? {
            return Ok(false);
        }
        let origin = coordinator_url(&server)?.origin().ascii_serialization();
        let path = state_file()?;
        let mut state = read(&path, &origin, &worker_id)?;
        if !state.pending_revocation && (!state.enabled || stopped()) {
            return Ok(false);
        }
        let _credential_use = crate::credential_use_permit()?;
        let connection = Connection::new(&server, &worker_id)?;
        if state.pending_revocation {
            revoke(&path, &mut state, &connection).await?;
            return Ok(false);
        }
        let oldest = system_unix_ms()?.saturating_sub(MAX_OBSERVATION_AGE_MS);
        if state.pending.as_ref().is_some_and(|report| report.observed_at_ms < oldest) {
            state.pending = None;
            write(&path, &state)?;
        }
        if state.pending.is_none() {
            if !state.profile_delivered {
                let mut profile = serde_json::to_value(crate::android_hardware_profile::inspect()?)
                    .map_err(|_| "Nieprawidłowy profil sprzętu")?;
                profile
                    .as_object_mut()
                    .ok_or("Nieprawidłowy profil sprzętu")?
                    .remove("schema_version");
                state.begin_report(Stream::Profile, random_nonce()?, system_unix_ms()?, profile)?;
            } else {
                let active = crate::android_local_llama::generation_active();
                let Some(snapshot) = crate::android_resource_snapshot::sample(foreground, active)?
                else {
                    return Ok(true);
                };
                let mut payload =
                    serde_json::to_value(snapshot).map_err(|_| "Nieprawidłowa próbka")?;
                let data = payload.as_object_mut().ok_or("Nieprawidłowa próbka")?;
                data.remove("schema_version");
                let sample_id = data
                    .remove("sample_id")
                    .and_then(|v| v.as_str().map(str::to_owned))
                    .ok_or("Brak identyfikatora próbki")?;
                if state.resource_delivered.as_deref() == Some(sample_id.as_str()) {
                    return Ok(true);
                }
                let observed = data
                    .remove("observed_at_ms")
                    .and_then(|v| v.as_u64())
                    .ok_or("Brak czasu próbki")?;
                state.begin_report(Stream::Resources, sample_id, observed, payload)?;
            }
            write(&path, &state)?;
        }
        if let Some(report) = &state.pending {
            connection.send(report).await?;
            state.finish_report();
            write(&path, &state)?;
        }
        Ok(true)
    }
}

#[cfg(target_os = "android")]
pub(crate) use platform::{set_sharing, sync};

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn persisted_report_keeps_identity_until_the_exact_receipt() {
        let mut state = State::new("https://arena.test", "android_test_01");
        let id = "a".repeat(32);
        let epoch = "b".repeat(32);
        let nonce = "c".repeat(32);
        assert!(state
            .begin_report(Stream::Resources, id.clone(), 20, json!({}))
            .is_err());
        state.enabled = true;
        state.epoch = Some(epoch.clone());
        state
            .begin_report(
                Stream::Resources,
                id.clone(),
                20,
                json!({"battery_percent": 0}),
            )
            .unwrap();
        assert!(state
            .begin_report(Stream::Resources, "d".repeat(32), 21, json!({}))
            .is_err());
        let mut reopened: State =
            serde_json::from_slice(&serde_json::to_vec(&state).unwrap()).unwrap();
        let expected = reopened.pending.as_ref().unwrap();
        let mut reply = ReportReply {
            schema_version: 1,
            worker_id: "android_test_01".into(),
            nonce: nonce.clone(),
            consent_epoch: epoch,
            stream_kind: Stream::Resources,
            sequence: 1,
            sample_id: id.clone(),
            received_at_ms: 30,
        };
        assert!(report_matches(&reply, expected, "android_test_01", &nonce));
        reply.sequence = 2;
        assert!(!report_matches(&reply, expected, "android_test_01", &nonce));
        reopened.finish_report();
        assert_eq!(reopened.resource_delivered.as_deref(), Some(id.as_str()));
        assert!(!reopened.profile_delivered);
    }

    #[test]
    fn consent_cannot_be_replayed_for_a_different_worker_or_attempt() {
        let mut reply = ConsentReply {
            schema_version: 1,
            worker_id: "android_test_01".into(),
            nonce: "a".repeat(32),
            enabled: true,
            consent_epoch: Some("b".repeat(32)),
        };
        assert!(consent_matches(&reply, "android_test_01", &"a".repeat(32)));
        assert!(!consent_matches(&reply, "android_test_02", &"a".repeat(32)));
        assert!(!consent_matches(&reply, "android_test_01", &"d".repeat(32)));
        reply.consent_epoch = None;
        assert!(!consent_matches(&reply, "android_test_01", &"a".repeat(32)));
    }
}
