//! Authenticated foreground telemetry; one durable outbox and fail-closed session.
//! No token is written to the journal. Native transport is Android-only.
use serde::{Deserialize, Serialize};
use serde_json::Value;

const MAX_STATE: u64 = 8192;
const MAX_AGE_MS: u64 = 24 * 60 * 60 * 1000;
const STATE_ERROR: &str = "Trwały stan telemetrii jest niedostępny";

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Stream {
    Profile,
    Resources,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Report {
    consent_epoch: String,
    stream_kind: Stream,
    sequence: u64,
    sample_id: String,
    observed_at_ms: u64,
    payload: Value,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Binding {
    origin: String,
    worker_id: String,
    generation: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Off,
    Enabling,
    On,
    RevokePending,
    Uncertain,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    format: u8,
    binding: Binding,
    mode: Mode,
    // Persisted before enable and retained throughout ON. Only the process
    // that wrote this random session ID may transmit. A new process replaces it
    // only after the Arena confirms that this exact consent epoch is active.
    session: Option<String>,
    epoch: Option<String>,
    last_sequence: u64,
    last_observed_ms: u64,
    profile_delivered: bool,
    resource_delivered: Option<String>,
    pending: Option<Report>,
    previous_binding_unresolved: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConsentReply {
    schema_version: u8,
    worker_id: String,
    nonce: String,
    enabled: bool,
    #[serde(deserialize_with = "required_optional")]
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

fn required_optional<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<String>, D::Error> {
    Option::<String>::deserialize(d)
}

fn valid_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
fn valid_optional(value: &Option<String>) -> bool {
    value.as_deref().map(valid_id).unwrap_or(true)
}
fn consent_matches(reply: &ConsentReply, worker_id: &str, nonce: &str) -> bool {
    reply.schema_version == 1
        && reply.worker_id == worker_id
        && reply.nonce == nonce
        && valid_optional(&reply.consent_epoch)
        && (!reply.enabled || reply.consent_epoch.is_some())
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
    fn new(binding: Binding) -> Self {
        Self {
            format: 1,
            binding,
            mode: Mode::Off,
            session: None,
            epoch: None,
            last_sequence: 0,
            last_observed_ms: 0,
            profile_delivered: false,
            resource_delivered: None,
            pending: None,
            previous_binding_unresolved: false,
        }
    }
    fn validate(&self) -> Result<(), String> {
        let bound = crate::credential_vault::coordinator_url(&self.binding.origin)
            .map(|url| url.origin().ascii_serialization() == self.binding.origin)
            .unwrap_or(false)
            && (8..=96).contains(&self.binding.worker_id.len())
            && self
                .binding
                .worker_id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
            && valid_id(&self.binding.generation);
        if self.format != 1
            || !bound
            || !valid_optional(&self.epoch)
            || !valid_optional(&self.session)
            || !valid_optional(&self.resource_delivered)
            || self.last_sequence > i64::MAX as u64
            || (self.mode == Mode::On && (self.epoch.is_none() || self.session.is_none()))
            || (self.mode == Mode::Enabling && self.session.is_none())
            || (!matches!(self.mode, Mode::On | Mode::Enabling) && self.session.is_some())
            || (self.mode == Mode::RevokePending && self.epoch.is_none())
            || self.pending.as_ref().is_some_and(|r| {
                self.mode != Mode::On
                    || Some(&r.consent_epoch) != self.epoch.as_ref()
                    || r.sequence != self.last_sequence
                    || r.sequence == 0
                    || !valid_id(&r.sample_id)
                    || r.observed_at_ms == 0
                    || r.observed_at_ms != self.last_observed_ms
                    || !r.payload.is_object()
            })
        {
            return Err(STATE_ERROR.into());
        }
        Ok(())
    }
    fn can_report(&self, binding: &Binding, session: &str) -> bool {
        self.validate().is_ok()
            && self.mode == Mode::On
            && &self.binding == binding
            && self.session.as_deref() == Some(session)
    }
    fn begin_enable(&mut self, session: &str, observed: Option<String>) {
        self.mode = Mode::Enabling;
        self.session = Some(session.into());
        self.epoch = observed;
        self.pending = None;
    }
    fn confirm_enable(&mut self, epoch: String, session: &str) -> Result<(), String> {
        if self.mode != Mode::Enabling
            || self.session.as_deref() != Some(session)
            || !valid_id(&epoch)
            || self.epoch.as_ref() == Some(&epoch)
        {
            return Err(STATE_ERROR.into());
        }
        self.mode = Mode::On;
        self.epoch = Some(epoch);
        self.last_sequence = 0;
        self.last_observed_ms = 0;
        self.profile_delivered = false;
        self.resource_delivered = None;
        self.pending = None;
        Ok(())
    }
    /// Continue a confirmed consent in a new process. The Arena must still hold
    /// the epoch which the user enabled; anything else needs a user action.
    fn resume(&mut self, session: &str, observed: &ConsentReply) -> bool {
        if self.mode != Mode::On {
            return false;
        }
        if !observed.enabled {
            self.confirm_off(observed.consent_epoch.clone());
            return false;
        }
        if observed.consent_epoch != self.epoch {
            self.uncertain();
            return false;
        }
        self.session = Some(session.into());
        true
    }
    fn stop_local(&mut self) {
        self.pending = None;
        self.session = None;
        self.mode = match self.mode {
            Mode::Off => Mode::Off,
            // An unacknowledged enable may have created a different epoch.
            Mode::Enabling | Mode::Uncertain => Mode::Uncertain,
            _ if self.epoch.is_some() => Mode::RevokePending,
            _ => Mode::Uncertain,
        };
    }
    fn uncertain(&mut self) {
        self.mode = Mode::Uncertain;
        self.session = None;
        self.pending = None;
    }
    fn confirm_off(&mut self, epoch: Option<String>) {
        self.mode = Mode::Off;
        self.session = None;
        self.epoch = epoch;
        self.pending = None;
    }
    fn begin_report(
        &mut self,
        stream_kind: Stream,
        sample_id: String,
        observed_at_ms: u64,
        payload: Value,
    ) -> Result<(), String> {
        if self.mode != Mode::On
            || self.session.is_none()
            || self.pending.is_some()
            || !valid_id(&sample_id)
            || observed_at_ms == 0
            || observed_at_ms < self.last_observed_ms
            || !payload.is_object()
        {
            return Err(STATE_ERROR.into());
        }
        let epoch = self
            .epoch
            .clone()
            .filter(|v| valid_id(v))
            .ok_or(STATE_ERROR)?;
        let sequence = self
            .last_sequence
            .checked_add(1)
            .filter(|n| *n <= i64::MAX as u64)
            .ok_or(STATE_ERROR)?;
        self.pending = Some(Report {
            consent_epoch: epoch,
            stream_kind,
            sequence,
            sample_id,
            observed_at_ms,
            payload,
        });
        self.last_sequence = sequence;
        self.last_observed_ms = observed_at_ms;
        Ok(())
    }
    fn expire_pending(&mut self, now: u64) -> Result<bool, String> {
        if now < self.last_observed_ms {
            return Err(STATE_ERROR.into());
        }
        if self
            .pending
            .as_ref()
            .is_some_and(|r| now - r.observed_at_ms >= MAX_AGE_MS)
        {
            // Never reuse the expired identity, including a cached observation.
            if let Some(report) = self.pending.take() {
                if report.stream_kind == Stream::Resources {
                    self.resource_delivered = Some(report.sample_id);
                }
            }
            return Ok(true);
        }
        Ok(false)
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

// Real file implementation is shared with host unit tests; fault injection
// runs at actual durability boundaries, not at a mock-only alternate path.
#[cfg(any(target_os = "android", all(test, unix)))]
mod journal {
    use super::*;
    use std::{
        fs::{self, File, OpenOptions},
        io::{Read, Write},
        os::unix::fs::OpenOptionsExt,
        path::Path,
    };
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub(super) enum Point {
        Create,
        Write,
        FileSync,
        Rename,
        DirSync,
        Readback,
    }
    pub(super) fn read(path: &Path) -> Result<Option<State>, String> {
        // A leftover staging file means the previous transaction is uncertain.
        // Never silently recover an ON record from it.
        match fs::symlink_metadata(path.with_extension("next")) {
            Ok(_) => return Err(STATE_ERROR.into()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            Err(_) => return Err(STATE_ERROR.into()),
        }
        let file = match File::open(path) {
            Ok(file) => file,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err(STATE_ERROR.into()),
        };
        let mut bytes = Vec::new();
        file.take(MAX_STATE + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| STATE_ERROR)?;
        if bytes.len() as u64 > MAX_STATE {
            return Err(STATE_ERROR.into());
        }
        let state: State = serde_json::from_slice(&bytes).map_err(|_| STATE_ERROR)?;
        state.validate()?;
        Ok(Some(state))
    }
    pub(super) fn has_quarantine(path: &Path) -> bool {
        [
            path.with_extension("invalid"),
            path.with_extension("invalid-next"),
        ]
        .iter()
        .any(|p| match fs::symlink_metadata(p) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
            _ => true,
        })
    }
    /// Only explicit reconciliation may quarantine ambiguous local files.
    /// Keep a bounded, private backup; never overwrite a previous quarantine.
    pub(super) fn quarantine(path: &Path) -> Result<(), String> {
        let pairs = [
            (path.to_path_buf(), path.with_extension("invalid")),
            (
                path.with_extension("next"),
                path.with_extension("invalid-next"),
            ),
        ];
        for (src, dst) in &pairs {
            match fs::symlink_metadata(src) {
                Ok(meta) if meta.file_type().is_file() => match fs::symlink_metadata(dst) {
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                    _ => return Err(STATE_ERROR.into()),
                },
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                _ => return Err(STATE_ERROR.into()),
            }
        }
        for (src, dst) in pairs {
            match fs::rename(src, dst) {
                Ok(()) => (),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                Err(_) => return Err(STATE_ERROR.into()),
            }
        }
        File::open(path.parent().ok_or(STATE_ERROR)?)
            .and_then(|dir| dir.sync_all())
            .map_err(|_| STATE_ERROR.into())
    }

    /// Durable opt-out request, written before waiting for any operation in
    /// flight, so killing the app at that moment cannot bring sharing back.
    pub(super) fn request_stop(path: &Path) -> Result<(), String> {
        OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .open(path.with_extension("stop"))
            .map_err(|_| STATE_ERROR)?;
        sync_directory(path)
    }
    /// Any doubt counts as a request to stop.
    pub(super) fn stop_requested(path: &Path) -> bool {
        !matches!(fs::symlink_metadata(path.with_extension("stop")),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound)
    }
    pub(super) fn clear_stop(path: &Path) -> Result<(), String> {
        match fs::remove_file(path.with_extension("stop")) {
            Ok(()) => sync_directory(path),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(_) => Err(STATE_ERROR.into()),
        }
    }
    /// Sharing is on by default only where nobody has decided yet: no journal,
    /// no archived journal and no stop request.
    pub(super) fn undecided(path: &Path) -> bool {
        matches!(read(path), Ok(None)) && !has_quarantine(path) && !stop_requested(path)
    }
    fn sync_directory(path: &Path) -> Result<(), String> {
        File::open(path.parent().ok_or(STATE_ERROR)?)
            .and_then(|dir| dir.sync_all())
            .map_err(|_| STATE_ERROR.into())
    }

    pub(super) fn write(
        path: &Path,
        state: &State,
        mut before: impl FnMut(Point) -> Result<(), String>,
    ) -> Result<(), String> {
        state.validate()?;
        let bytes = serde_json::to_vec(state).map_err(|_| STATE_ERROR)?;
        if bytes.len() as u64 > MAX_STATE {
            return Err(STATE_ERROR.into());
        }
        let staged = path.with_extension("next");
        before(Point::Create)?;
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&staged)
            .map_err(|_| STATE_ERROR)?;
        before(Point::Write)?;
        file.write_all(&bytes).map_err(|_| STATE_ERROR)?;
        before(Point::FileSync)?;
        file.sync_all().map_err(|_| STATE_ERROR)?;
        before(Point::Rename)?;
        fs::rename(&staged, path).map_err(|_| STATE_ERROR)?;
        before(Point::DirSync)?;
        File::open(path.parent().ok_or(STATE_ERROR)?)
            .and_then(|dir| dir.sync_all())
            .map_err(|_| STATE_ERROR)?;
        before(Point::Readback)?;
        if read(path)?.as_ref() != Some(state) {
            return Err(STATE_ERROR.into());
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Failure {
    Retry,
    Auth,
    Consent,
    Conflict,
    Invalid,
    #[cfg(target_os = "android")]
    Paused,
}
fn classify_status(code: u16) -> Failure {
    match code {
        401 => Failure::Auth,
        403 => Failure::Consent,
        409 => Failure::Conflict,
        408 | 429 | 500..=599 => Failure::Retry,
        _ => Failure::Invalid,
    }
}
fn request_body(
    fields: &Value,
    worker_id: &str,
    token: &str,
    nonce: &str,
) -> Result<Vec<u8>, Failure> {
    let mut request = fields.clone();
    let body = request.as_object_mut().ok_or(Failure::Invalid)?;
    for key in ["schema_version", "worker_id", "token", "nonce"] {
        if body.contains_key(key) {
            return Err(Failure::Invalid);
        }
    }
    body.insert("schema_version".into(), serde_json::json!(1));
    body.insert("worker_id".into(), serde_json::json!(worker_id));
    body.insert("token".into(), serde_json::json!(token));
    body.insert("nonce".into(), serde_json::json!(nonce));
    let raw = serde_json::to_vec(&request).map_err(|_| Failure::Invalid)?;
    if raw.len() > 2048 {
        return Err(Failure::Invalid);
    }
    Ok(raw)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum RevokeObservation {
    Off,
    SameEpoch,
    Conflict,
}
fn revoke_observation(state: &State, observed: &ConsentReply) -> RevokeObservation {
    if !observed.enabled {
        RevokeObservation::Off
    } else if state.epoch == observed.consent_epoch {
        RevokeObservation::SameEpoch
    } else {
        RevokeObservation::Conflict
    }
}

fn retry_after_ms(header: Option<&str>) -> u64 {
    // Delta-seconds only, bounded by the local retry policy. Invalid/date
    // values fall back to bounded backoff.
    header
        .and_then(|v| v.parse::<u64>().ok())
        .map(|v| v.min(60) * 1000)
        .unwrap_or(0)
}

use std::sync::atomic::{AtomicU64, Ordering};
struct Control(AtomicU64);
impl Control {
    const fn new() -> Self {
        Self(AtomicU64::new(1))
    }
    fn generation(&self) -> u64 {
        self.0.load(Ordering::Acquire)
    }
    fn stop(&self) -> bool {
        let mut current = self.generation();
        loop {
            let Some(next) = current.checked_add(2).map(|v| v | 1) else {
                return false;
            };
            match self
                .0
                .compare_exchange_weak(current, next, Ordering::AcqRel, Ordering::Acquire)
            {
                Ok(_) => return true,
                Err(actual) => current = actual,
            }
        }
    }
    /// Nothing in this process has enabled or stopped sharing yet.
    fn fresh(&self) -> bool {
        self.generation() == 1
    }
    fn unchanged(&self, generation: u64) -> bool {
        self.generation() == generation
    }
    fn active(&self, generation: u64) -> bool {
        generation & 1 == 0 && self.unchanged(generation)
    }
    fn enable(&self, generation: u64) -> bool {
        if generation > u64::MAX - 2 {
            return false;
        }
        self.0
            .compare_exchange(
                generation,
                generation & !1,
                Ordering::AcqRel,
                Ordering::Acquire,
            )
            .is_ok()
    }
}
const RETRY_DELAYS_MS: [u64; 3] = [0, 250, 1000];

#[cfg(target_os = "android")]
mod platform;
#[cfg(target_os = "android")]
pub(crate) use platform::{consented, pause, reconcile, set_sharing, sync};

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn binding() -> Binding {
        Binding {
            origin: "https://arena.example".into(),
            worker_id: "android_test_01".into(),
            generation: "a".repeat(32),
        }
    }
    fn enabled() -> State {
        let mut state = State::new(binding());
        state.begin_enable(&"b".repeat(32), None);
        state
            .confirm_enable("c".repeat(32), &"b".repeat(32))
            .unwrap();
        state
    }

    #[test]
    fn restart_and_new_credential_generation_cannot_adopt_on() {
        let state = enabled();
        let recovered: State =
            serde_json::from_slice(&serde_json::to_vec(&state).unwrap()).unwrap();
        assert!(recovered.can_report(&binding(), &"b".repeat(32)));
        assert!(!recovered.can_report(&binding(), &"d".repeat(32)));
        let mut changed = binding();
        changed.generation = "e".repeat(32);
        assert!(!recovered.can_report(&changed, &"b".repeat(32)));
        changed = binding();
        changed.origin = "https://other.example".into();
        assert!(!recovered.can_report(&changed, &"b".repeat(32)));
        changed = binding();
        changed.worker_id = "android_test_02".into();
        assert!(!recovered.can_report(&changed, &"b".repeat(32)));
    }
    fn observed(enabled: bool, epoch: Option<String>) -> ConsentReply {
        ConsentReply {
            schema_version: 1,
            worker_id: binding().worker_id,
            nonce: "a".repeat(32),
            enabled,
            consent_epoch: epoch,
        }
    }
    #[test]
    fn restart_resumes_only_the_consent_still_active_in_the_arena() {
        let next = "d".repeat(32);
        let mut state = enabled();
        state
            .begin_report(Stream::Resources, "e".repeat(32), 20, json!({}))
            .unwrap();
        let pending = state.pending.clone();
        assert!(!state.can_report(&binding(), &next));
        assert!(state.resume(&next, &observed(true, state.epoch.clone())));
        assert!(state.can_report(&binding(), &next));
        // The unconfirmed report keeps its identity, so the Arena deduplicates it.
        assert_eq!(state.pending, pending);
        assert_eq!(state.last_sequence, 1);

        let mut state = enabled();
        assert!(!state.resume(&next, &observed(false, Some("f".repeat(32)))));
        assert_eq!(state.mode, Mode::Off);
        assert!(state.validate().is_ok());

        let mut state = enabled();
        assert!(!state.resume(&next, &observed(true, Some("f".repeat(32)))));
        assert_eq!(state.mode, Mode::Uncertain);
        assert!(state.validate().is_ok());
    }
    #[test]
    fn restart_never_resumes_withdrawn_or_unconfirmed_consent() {
        let next = "d".repeat(32);
        let mut revoked = enabled();
        revoked.stop_local();
        let mut enabling = State::new(binding());
        enabling.begin_enable(&"b".repeat(32), Some("c".repeat(32)));
        let mut uncertain = enabled();
        uncertain.uncertain();
        for mut state in [State::new(binding()), revoked, enabling, uncertain] {
            let before = state.clone();
            assert!(!state.resume(&next, &observed(true, Some("c".repeat(32)))));
            assert_eq!(state, before);
        }
    }
    #[test]
    fn only_an_untouched_process_may_resume() {
        let c = Control::new();
        assert!(c.fresh());
        assert!(c.enable(c.generation()));
        assert!(!c.fresh());
        assert!(c.stop());
        assert!(!c.fresh());
        let c = Control::new();
        assert!(c.stop());
        assert!(!c.fresh());
    }
    #[test]
    fn enable_intent_lost_ack_and_same_epoch_never_authorize() {
        let mut s = State::new(binding());
        s.begin_enable(&"b".repeat(32), Some("c".repeat(32)));
        assert!(!s.can_report(&binding(), &"b".repeat(32)));
        assert!(s.confirm_enable("c".repeat(32), &"b".repeat(32)).is_err());
        assert!(s.confirm_enable("d".repeat(32), &"f".repeat(32)).is_err());
        s.stop_local();
        assert_eq!(s.mode, Mode::Uncertain);
        assert!(s.session.is_none());
        assert!(!s.can_report(&binding(), &"b".repeat(32)));
    }
    #[test]
    fn disable_fences_inflight_enable_and_retry() {
        let c = Control::new();
        let enabling = c.generation();
        assert!(c.stop());
        assert!(!c.enable(enabling));
        let next = c.generation();
        assert!(c.enable(next));
        let sending = c.generation();
        assert!(c.active(sending));
        assert!(c.stop());
        assert!(!c.active(sending));
        assert!(!c.enable(sending));
        c.0.store(u64::MAX, Ordering::Release);
        assert!(!c.stop());
        assert!(!c.enable(u64::MAX));
    }
    #[test]
    fn retry_identity_and_exact_receipt() {
        let mut state = enabled();
        state
            .begin_report(
                Stream::Resources,
                "d".repeat(32),
                20,
                json!({"battery_percent":0}),
            )
            .unwrap();
        assert!(state
            .begin_report(Stream::Resources, "e".repeat(32), 21, json!({}))
            .is_err());
        let serialized = serde_json::to_vec(&state).unwrap();
        let mut reopened: State = serde_json::from_slice(&serialized).unwrap();
        assert_eq!(reopened.pending, state.pending);
        let r = reopened.pending.as_ref().unwrap();
        let mut ack = ReportReply {
            schema_version: 1,
            worker_id: binding().worker_id,
            nonce: "f".repeat(32),
            consent_epoch: r.consent_epoch.clone(),
            stream_kind: r.stream_kind,
            sequence: r.sequence,
            sample_id: r.sample_id.clone(),
            received_at_ms: 30,
        };
        assert!(report_matches(&ack, r, "android_test_01", &"f".repeat(32)));
        assert!(!report_matches(&ack, r, "android_test_01", &"a".repeat(32)));
        ack.sequence += 1;
        assert!(!report_matches(&ack, r, "android_test_01", &"f".repeat(32)));
        ack.sequence -= 1;
        ack.received_at_ms = 0;
        assert!(!report_matches(&ack, r, "android_test_01", &"f".repeat(32)));
        reopened.finish_report();
        assert_eq!(reopened.resource_delivered, Some("d".repeat(32)));
        assert_eq!(reopened.last_sequence, 1);
        assert!(reopened.pending.is_none());
    }
    #[test]
    fn strict_consent_reply_requires_null_field_and_exact_attempt() {
        let raw = json!({"schema_version":1,"worker_id":"android_test_01","nonce":"a".repeat(32),"enabled":false});
        assert!(serde_json::from_value::<ConsentReply>(raw.clone()).is_err());
        let mut raw = raw;
        raw["consent_epoch"] = Value::Null;
        let reply: ConsentReply = serde_json::from_value(raw.clone()).unwrap();
        assert!(consent_matches(&reply, "android_test_01", &"a".repeat(32)));
        assert!(!consent_matches(&reply, "android_test_02", &"a".repeat(32)));
        raw["enabled"] = json!(true);
        assert!(!consent_matches(
            &serde_json::from_value(raw.clone()).unwrap(),
            "android_test_01",
            &"a".repeat(32)
        ));
        raw["extra"] = json!(1);
        assert!(serde_json::from_value::<ConsentReply>(raw).is_err());
    }
    #[test]
    fn expiry_discards_without_reusing_identity_and_rollback_fences() {
        let mut s = enabled();
        s.begin_report(Stream::Profile, "d".repeat(32), 20, json!({}))
            .unwrap();
        assert!(s.expire_pending(19).is_err());
        assert!(!s.expire_pending(20 + MAX_AGE_MS - 1).unwrap());
        assert!(s.expire_pending(20 + MAX_AGE_MS).unwrap());
        assert!(!s.profile_delivered);
        s.begin_report(Stream::Profile, "e".repeat(32), 20 + MAX_AGE_MS, json!({}))
            .unwrap();
        assert_eq!(s.last_sequence, 2);
        s.finish_report();
        s.begin_report(
            Stream::Resources,
            "f".repeat(32),
            20 + MAX_AGE_MS,
            json!({}),
        )
        .unwrap();
        assert!(s.expire_pending(20 + 2 * MAX_AGE_MS).unwrap());
        assert_eq!(s.resource_delivered, Some("f".repeat(32)));
        s.last_sequence = i64::MAX as u64;
        assert!(s
            .begin_report(
                Stream::Resources,
                "1".repeat(32),
                20 + 2 * MAX_AGE_MS,
                json!({})
            )
            .is_err());
    }
    #[test]
    fn wire_retries_change_only_nonce_and_enforce_exact_body_limit() {
        let mut state = enabled();
        state
            .begin_report(
                Stream::Resources,
                "d".repeat(32),
                20,
                json!({"battery_percent":0}),
            )
            .unwrap();
        let fields = serde_json::to_value(state.pending.as_ref().unwrap()).unwrap();
        let secret = "s".repeat(43);
        let one = request_body(&fields, "android_test_01", &secret, &"a".repeat(32)).unwrap();
        let two = request_body(&fields, "android_test_01", &secret, &"b".repeat(32)).unwrap();
        let mut a: Value = serde_json::from_slice(&one).unwrap();
        let mut b: Value = serde_json::from_slice(&two).unwrap();
        assert_ne!(a["nonce"], b["nonce"]);
        a.as_object_mut().unwrap().remove("nonce");
        b.as_object_mut().unwrap().remove("nonce");
        assert_eq!(a, b);
        assert!(request_body(
            &json!({"token":"unexpected"}),
            "android_test_01",
            &secret,
            &"a".repeat(32)
        )
        .is_err());
        assert!(request_body(
            &json!({"payload":"x".repeat(2048)}),
            "android_test_01",
            &secret,
            &"a".repeat(32)
        )
        .is_err());
        assert!(!serde_json::to_string(&state).unwrap().contains(&secret));
    }
    #[test]
    fn lost_disable_ack_can_confirm_off_but_cannot_adopt_new_enabled_epoch() {
        let mut state = enabled();
        state.stop_local();
        let mut reply = ConsentReply {
            schema_version: 1,
            worker_id: binding().worker_id,
            nonce: "a".repeat(32),
            enabled: true,
            consent_epoch: state.epoch.clone(),
        };
        assert_eq!(
            revoke_observation(&state, &reply),
            RevokeObservation::SameEpoch
        );
        reply.consent_epoch = Some("d".repeat(32));
        assert_eq!(
            revoke_observation(&state, &reply),
            RevokeObservation::Conflict
        );
        reply.enabled = false;
        assert_eq!(revoke_observation(&state, &reply), RevokeObservation::Off);
        assert_eq!(state.mode, Mode::RevokePending);
    }
    #[test]
    fn retry_policy_is_bounded_and_terminal_errors_are_not_retried() {
        assert_eq!(RETRY_DELAYS_MS, [0, 250, 1000]);
        for code in [408, 429, 500, 503, 599] {
            assert_eq!(classify_status(code), Failure::Retry);
        }
        for code in [400, 413, 415, 302] {
            assert_eq!(classify_status(code), Failure::Invalid);
        }
        assert_eq!(classify_status(401), Failure::Auth);
        assert_eq!(classify_status(403), Failure::Consent);
        assert_eq!(classify_status(409), Failure::Conflict);
        assert_eq!(retry_after_ms(Some("12")), 12000);
        assert_eq!(retry_after_ms(Some("999999")), 60000);
        assert_eq!(retry_after_ms(Some("-1")), 0);
        assert_eq!(retry_after_ms(None), 0);
    }
    #[test]
    fn stop_removes_pending_without_adopting_an_unknown_epoch() {
        let mut s = enabled();
        s.begin_report(Stream::Resources, "d".repeat(32), 20, json!({}))
            .unwrap();
        s.stop_local();
        assert_eq!(s.mode, Mode::RevokePending);
        assert!(s.pending.is_none() && s.session.is_none());
        assert_eq!(s.epoch, Some("c".repeat(32)));
        s.confirm_off(Some("e".repeat(32)));
        assert_eq!(s.mode, Mode::Off);
        assert!(!s.can_report(&binding(), &"b".repeat(32)));
    }

    #[cfg(unix)]
    mod durable {
        use super::*;
        use std::{fs, os::unix::fs::PermissionsExt, path::PathBuf};
        struct Directory(PathBuf);
        impl Directory {
            fn new() -> Self {
                let mut bytes = [0u8; 16];
                getrandom::fill(&mut bytes).unwrap();
                let id: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
                let path = std::env::temp_dir().join(format!("arena-telemetry-test-{id}"));
                fs::create_dir(&path).unwrap();
                Self(path)
            }
        }
        impl Drop for Directory {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }

        #[test]
        fn journal_is_private_and_roundtrips_pending_report() {
            let dir = Directory::new();
            let path = dir.0.join("journal.json");
            let mut s = enabled();
            s.begin_report(
                Stream::Resources,
                "d".repeat(32),
                20,
                json!({"battery_percent":0}),
            )
            .unwrap();
            journal::write(&path, &s, |_| Ok(())).unwrap();
            assert_eq!(
                fs::metadata(&path).unwrap().permissions().mode() & 0o777,
                0o600
            );
            assert_eq!(journal::read(&path).unwrap(), Some(s));
            assert!(!String::from_utf8(fs::read(&path).unwrap())
                .unwrap()
                .contains("\"token\""));
        }
        #[test]
        fn stop_request_survives_restart_until_cleared() {
            let dir = Directory::new();
            let path = dir.0.join("journal.json");
            journal::write(&path, &enabled(), |_| Ok(())).unwrap();
            assert!(!journal::stop_requested(&path));
            journal::clear_stop(&path).unwrap();
            journal::request_stop(&path).unwrap();
            journal::request_stop(&path).unwrap();
            assert!(journal::stop_requested(&path));
            assert_eq!(journal::read(&path).unwrap(), Some(enabled()));
            journal::clear_stop(&path).unwrap();
            assert!(!journal::stop_requested(&path));
        }
        #[test]
        fn default_on_never_overrides_a_decision() {
            let dir = Directory::new();
            let path = dir.0.join("journal.json");
            assert!(journal::undecided(&path));
            // Turned off before sharing ever started: there is no journal yet.
            journal::request_stop(&path).unwrap();
            assert!(!journal::undecided(&path));
            journal::clear_stop(&path).unwrap();
            assert!(journal::undecided(&path));
            let mut state = enabled();
            state.stop_local();
            state.confirm_off(Some("e".repeat(32)));
            journal::write(&path, &state, |_| Ok(())).unwrap();
            assert!(!journal::undecided(&path));
            fs::write(&path, b"invalid").unwrap();
            assert!(!journal::undecided(&path));
            journal::quarantine(&path).unwrap();
            assert!(!journal::undecided(&path));
        }
        #[test]
        fn every_write_failure_blocks_restart_even_when_old_on_survives() {
            for point in [
                journal::Point::Create,
                journal::Point::Write,
                journal::Point::FileSync,
                journal::Point::Rename,
                journal::Point::DirSync,
                journal::Point::Readback,
            ] {
                let dir = Directory::new();
                let path = dir.0.join("journal.json");
                let mut s = enabled();
                s.begin_report(Stream::Resources, "d".repeat(32), 20, json!({}))
                    .unwrap();
                journal::write(&path, &s, |_| Ok(())).unwrap();
                let control = Control::new();
                assert!(control.enable(control.generation()));
                let inflight = control.generation();
                assert!(control.stop());
                s.stop_local();
                assert!(journal::write(&path, &s, |p| if p == point {
                    Err("injected".into())
                } else {
                    Ok(())
                })
                .is_err());
                assert!(!control.active(inflight));
                if let Ok(Some(reopened)) = journal::read(&path) {
                    assert!(
                        !reopened.can_report(&binding(), &"f".repeat(32)),
                        "{point:?}"
                    );
                }
            }
        }
        #[test]
        fn failure_before_enable_commit_never_opens_session() {
            for point in [
                journal::Point::Create,
                journal::Point::Write,
                journal::Point::FileSync,
                journal::Point::Rename,
                journal::Point::DirSync,
                journal::Point::Readback,
            ] {
                let dir = Directory::new();
                let path = dir.0.join("journal.json");
                let mut s = State::new(binding());
                s.begin_enable(&"b".repeat(32), None);
                journal::write(&path, &s, |_| Ok(())).unwrap();
                s.confirm_enable("c".repeat(32), &"b".repeat(32)).unwrap();
                assert!(journal::write(&path, &s, |p| if p == point {
                    Err("injected".into())
                } else {
                    Ok(())
                })
                .is_err());
                let control = Control::new(); // no enable() until durable write succeeds
                assert!(!control.active(control.generation()));
                if let Ok(Some(reopened)) = journal::read(&path) {
                    assert!(
                        !reopened.can_report(&binding(), &"f".repeat(32)),
                        "{point:?}"
                    );
                }
            }
        }
        #[test]
        fn corrupt_or_staged_journal_requires_explicit_bounded_quarantine() {
            let dir = Directory::new();
            let path = dir.0.join("journal.json");
            fs::write(&path, b"invalid").unwrap();
            fs::write(path.with_extension("next"), b"unfinished").unwrap();
            assert!(journal::read(&path).is_err());
            journal::quarantine(&path).unwrap();
            assert!(journal::has_quarantine(&path));
            assert_eq!(
                fs::read(path.with_extension("invalid")).unwrap(),
                b"invalid"
            );
            assert_eq!(
                fs::read(path.with_extension("invalid-next")).unwrap(),
                b"unfinished"
            );
            let mut state = State::new(binding());
            state.uncertain();
            state.previous_binding_unresolved = true;
            journal::write(&path, &state, |_| Ok(())).unwrap();
            assert!(!journal::read(&path)
                .unwrap()
                .unwrap()
                .can_report(&binding(), &"b".repeat(32)));
            fs::write(&path, b"second corruption").unwrap();
            assert!(journal::quarantine(&path).is_err());
            assert_eq!(
                fs::read(path.with_extension("invalid")).unwrap(),
                b"invalid"
            );
        }
        #[test]
        fn oversized_and_invalid_journal_rejected() {
            let dir = Directory::new();
            let path = dir.0.join("journal.json");
            fs::write(&path, vec![b' '; MAX_STATE as usize + 1]).unwrap();
            assert!(journal::read(&path).is_err());
            let mut state = enabled();
            state.format = 2;
            assert!(journal::write(&path, &state, |_| Ok(())).is_err());
        }
    }
}
