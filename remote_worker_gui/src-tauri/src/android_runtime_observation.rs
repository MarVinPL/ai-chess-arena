//! Bounded local diagnostic state, sharing the executor's existing observations.
//! No collector, network, persistent journal, permission or execution authority.
use crate::android_model_lifecycle::{LifecycleMeasurements, MeasurementSample, OwnerObservations};
use serde::Serialize;
use std::sync::{Mutex, OnceLock};

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct EffectiveContext {
    context_tokens: u32,
    batch_tokens: u32,
    micro_batch_tokens: u32,
    threads: u32,
    batch_threads: u32,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct NativeObservation {
    phase: &'static str,
    // Source revision + SHA256 of build inputs; not a remote attestation.
    build_identity: Option<String>,
    configured_backend: Option<&'static str>,
    effective_context: Option<EffectiveContext>,
    effective_context_source: Option<&'static str>,
}

impl NativeObservation {
    pub(crate) fn from_bridge(raw: [u64; 7], build_identity: Option<&str>) -> Option<Self> {
        let phase = match raw[0] {
            0 => "no_model", 1 => "loading", 2 => "loaded",
            3 => "generating", 4 => "unloading", _ => return None,
        };
        let build_identity = build_identity.filter(|s| {
            let Some((revision, hash)) = s.split_once(':') else { return false; };
            revision.len() == 40 && hash.len() == 64 &&
                revision.bytes().chain(hash.bytes()).all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        }).map(str::to_owned);
        let effective_context = match raw[1] {
            0 if raw[2..].iter().all(|v| *v == 0) => None,
            1 if matches!(phase, "loaded" | "generating" | "unloading")
                && raw[2..].iter().all(|v| (1..=u32::MAX as u64).contains(v)) => Some(EffectiveContext {
                    context_tokens: raw[2] as u32, batch_tokens: raw[3] as u32,
                    micro_batch_tokens: raw[4] as u32, threads: raw[5] as u32,
                    batch_threads: raw[6] as u32,
                }),
            _ => return None,
        };
        let effective_context_source = effective_context.as_ref().map(|_| "last_context_getters");
        Some(Self { phase, configured_backend: build_identity.as_ref().map(|_| "llama.cpp-cpu"),
            build_identity, effective_context, effective_context_source })
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct SessionIdentity {
    pub(crate) session_id: String,
    pub(crate) model_id: u64,
    pub(crate) version_id: u64,
    pub(crate) decision_id: u64,
    pub(crate) sha256: String,
    pub(crate) size_bytes: u64,
}

#[derive(Clone)]
struct Active {
    identity: SessionIdentity,
    owner: OwnerObservations,
}
#[derive(Clone, Debug, PartialEq, Eq)]
struct ActiveView {
    identity: SessionIdentity,
    lifecycle: LifecycleMeasurements,
    join_state: u8,
}

#[derive(Clone, Debug, Serialize)]
struct LastOutcome {
    identity: SessionIdentity,
    outcome: &'static str,
    observed_at_ms: Option<u64>,
    lifecycle: LifecycleMeasurements,
    measurement: Option<MeasurementSample>,
}

#[derive(Default)]
struct State {
    revision: u64,
    active: Option<Active>,
    last: Option<LastOutcome>,
}

#[derive(Default)]
struct ObservationStore(Mutex<State>);

impl ObservationStore {
    fn begin(&self, identity: SessionIdentity, owner: OwnerObservations) -> Option<Scope<'_>> {
        let mut state = self.0.lock().ok()?;
        // Never replace an active owner or alter the execution permit.
        if state.active.is_some() { return None; }
        if state.revision >= u64::MAX - 1 { return None; }
        state.revision += 1;
        state.active = Some(Active { identity: identity.clone(), owner });
        Some(Scope { store: self, identity })
    }
    fn view(&self) -> Option<(Option<ActiveView>, Option<LastOutcome>, u64)> {
        let state = self.0.try_lock().ok()?;
        let active = match &state.active {
            Some(a) => Some(ActiveView { identity: a.identity.clone(),
                lifecycle: a.owner.try_snapshot()?, join_state: a.owner.join_state() }),
            None => None,
        };
        Some((active, state.last.clone(), state.revision))
    }
    fn finish(&self, identity: &SessionIdentity, measurement: Option<&MeasurementSample>, dropping: bool) {
        let Ok(mut state) = self.0.lock() else { return; };
        let Some(active) = &state.active else { return; };
        if &active.identity != identity { return; }
        let owner = active.owner.clone();
        let join_state = owner.join_state();
        if join_state == 0 && !dropping { return; }
        state.active = None;
        state.revision = state.revision.saturating_add(1);
        let lifecycle = owner.snapshot();
        if join_state == 0 { return; } // no join observed, e.g. spawn failed
        let measurement = measurement.filter(|m| join_state == 1 && m.belongs_to(identity))
            .map(MeasurementSample::local_observation);
        let outcome = match (join_state, measurement.is_some()) {
            (1, true) => "local_generation_completed",
            (3, _) => "cancelled_or_failed_after_join",
            _ => "local_generation_failed",
        };
        state.last = Some(LastOutcome { identity: identity.clone(), outcome,
            observed_at_ms: crate::android_update_coordinator::system_unix_ms().ok(),
            lifecycle, measurement });
    }
}
struct Scope<'a> {
    store: &'a ObservationStore,
    identity: SessionIdentity,
}
impl Scope<'_> {
    fn complete(&self, measurement: Option<&MeasurementSample>) {
        self.store.finish(&self.identity, measurement, false);
    }
}
impl Drop for Scope<'_> {
    fn drop(&mut self) { self.store.finish(&self.identity, None, true); }
}

static STORE: OnceLock<ObservationStore> = OnceLock::new();
static PROCESS_ID: OnceLock<Option<String>> = OnceLock::new();

pub(crate) struct LocalOwnerObservationScope(Option<Scope<'static>>);
impl LocalOwnerObservationScope {
    pub(crate) fn new(session: Option<&crate::android_model_lifecycle::MeasurementSession>,
                      owner: OwnerObservations) -> Self {
        Self(session.and_then(|s| STORE.get_or_init(ObservationStore::default).begin(s.identity(), owner)))
    }
    pub(crate) fn complete(&self, measurement: Option<&MeasurementSample>) {
        if let Some(scope) = &self.0 { scope.complete(measurement); }
    }
}

#[derive(Debug, Serialize)]
pub(crate) struct RuntimeSnapshot {
    schema_version: u32,
    process_session_id: Option<String>,
    observed_at_ms: Option<u64>,
    native: Option<NativeObservation>,
    owner_session_id: Option<String>,
    configuration_generation: Option<String>,
    current_session: Option<SessionIdentity>,
    verified_digest: Option<String>,
    last_outcome: Option<LastOutcome>,
    // Never equate diagnostics with readiness or STOP proof.
    coordinator_readiness: Option<bool>,
}
impl RuntimeSnapshot {
    pub(crate) fn phase(&self) -> &'static str {
        self.native.as_ref().map_or("unknown", |native| native.phase)
    }
}

fn read(store: &ObservationStore, query: impl FnOnce() -> Option<NativeObservation>,
        process_session_id: Option<String>) -> RuntimeSnapshot {
    // A racing owner transition may invalidate correlation. Never hold the
    // diagnostic mutex across a native read or wait for the owner.
    let before = store.view();
    let mut native = query();
    let after = store.view();
    let stable = matches!((&before, &after), (Some((a, _, ar)), Some((b, _, br))) if a == b && ar == br);
    let mut owner_session_id = None;
    let mut current_session = None;
    let mut verified_digest = None;
    if stable {
        if let (Some((Some(active), _, _)), Some(n)) = (&after, &native) {
            if active.join_state == 0 { owner_session_id = Some(active.identity.session_id.clone()); }
            if active.join_state == 0 && active.lifecycle.load_ns.is_some()
                && active.lifecycle.cleanup_ns.is_none() && matches!(n.phase, "loaded" | "generating") {
                current_session = Some(active.identity.clone());
                verified_digest = Some(active.identity.sha256.clone());
            }
        }
    } else {
        native = None; // cannot combine phase/parameters from different owners
    }
    RuntimeSnapshot { schema_version: 1, process_session_id,
        observed_at_ms: crate::android_update_coordinator::system_unix_ms().ok(),
        native, configuration_generation: owner_session_id.clone(), owner_session_id,
        current_session, verified_digest,
        last_outcome: after.and_then(|(_, last, _)| last), coordinator_readiness: None }
}
pub(crate) fn read_runtime_snapshot(query: impl FnOnce() -> Option<NativeObservation>) -> RuntimeSnapshot {
    read(STORE.get_or_init(ObservationStore::default), query,
        PROCESS_ID.get_or_init(|| crate::android_update_coordinator::random_nonce().ok()).clone())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::android_model_lifecycle::{MeasurementSession, NativeMeasurements};
    use crate::android_model_source::ApprovedGguf;
    use std::time::Instant;

    fn session(n: u64) -> MeasurementSession {
        MeasurementSession::new(&ApprovedGguf {
            model_id: n, version_id: 8, decision_id: 9, sha256: "a".repeat(64),
            size_bytes: 4096,
            source_url: format!("https://huggingface.co/a/b/resolve/{}/m.gguf", "1".repeat(40)),
        }).unwrap()
    }
    fn native(phase: u64) -> Option<NativeObservation> {
        NativeObservation::from_bridge([phase,0,0,0,0,0,0], None)
    }
    fn sample(s: &MeasurementSession) -> MeasurementSample {
        s.sample("inference",16,NativeMeasurements::from_native([12,1,100,200,2,30,40,50,500],16).unwrap()).unwrap()
    }
    #[test]
    fn actual_context_and_build_are_not_declared_defaults() {
        let id = format!("{}:{}", "a".repeat(40), "b".repeat(64));
        let v = NativeObservation::from_bridge([3,1,2112,512,256,3,4],Some(&id)).unwrap();
        assert_eq!(v.build_identity.as_deref(),Some(id.as_str()));
        assert_eq!(v.effective_context.unwrap().context_tokens,2112);
        assert!(NativeObservation::from_bridge([0,1,1,1,1,1,1],None).is_none());
        assert!(NativeObservation::from_bridge([3,1,0,1,1,1,1],None).is_none());
        assert!(NativeObservation::from_bridge([3,0,1,0,0,0,0],None).is_none());
        assert!(NativeObservation::from_bridge([9,0,0,0,0,0,0],None).is_none());
        assert!(NativeObservation::from_bridge([0,0,0,0,0,0,0],Some("private/path")).unwrap().build_identity.is_none());
    }
    #[test]
    fn verified_identity_requires_loaded_owner_and_stable_read() {
        let store=ObservationStore::default();
        let s=session(7);
        let owner=OwnerObservations::default();
        let _scope=store.begin(s.identity(),owner.clone()).unwrap();
        assert!(read(&store,||native(1),None).verified_digest.is_none());
        assert!(read(&store,||native(2),None).verified_digest.is_none());
        owner.loaded(Instant::now());
        let v=read(&store,||native(3),None);
        assert_eq!(v.current_session,Some(s.identity()));
        assert_eq!(v.verified_digest,Some("a".repeat(64)));
        assert!(v.coordinator_readiness.is_none());
        let raced=read(&store,|| { owner.cleaned(Instant::now()); native(3) },None);
        assert_eq!(raced.phase(),"unknown");
        assert!(raced.current_session.is_none());
    }
    #[test]
    fn last_result_only_after_join_and_isolated_between_sessions() {
        let store=ObservationStore::default();
        let a=session(7);
        let b=session(8);
        let o=OwnerObservations::default();
        let scope=store.begin(a.identity(),o.clone()).unwrap();
        assert!(store.begin(b.identity(),OwnerObservations::default()).is_none());
        // Completion without observed join cannot publish a sample or clear
        // the owner while its thread is still running.
        scope.complete(Some(&sample(&a)));
        assert!(store.view().unwrap().1.is_none());
        assert_eq!(store.view().unwrap().0.unwrap().identity,a.identity());
        o.loaded(Instant::now());
        o.cleaned(Instant::now());
        o.joined(true);
        scope.complete(Some(&sample(&a)));
        let last=store.view().unwrap().1.unwrap();
        assert_eq!(last.identity,a.identity());
        assert_eq!(last.outcome,"local_generation_completed");
        assert!(last.measurement.is_some());
        let json = serde_json::to_string(&last).unwrap();
        assert!(!json.contains("huggingface.co"));
        assert!(!json.contains("source_url"));
        assert!(!json.contains("lease_token"));
        assert_eq!(serde_json::to_value(&last).unwrap()["measurement"]["resources"], serde_json::Value::Null);
        let next=OwnerObservations::default();
        let scope_b=store.begin(b.identity(),next.clone()).unwrap();
        drop(scope); // old scope cannot overwrite new session
        assert_eq!(store.view().unwrap().0.unwrap().identity,b.identity());
        next.joined(true);
        scope_b.complete(Some(&sample(&a))); // cross-session sample rejected
        let last=store.view().unwrap().1.unwrap();
        assert_eq!(last.identity,b.identity());
        assert_eq!(last.outcome,"local_generation_failed");
        assert!(last.measurement.is_none());
    }
    #[test]
    fn cancellation_and_error_do_not_invent_measurements_or_success() {
        let store=ObservationStore::default();
        let a=session(7);
        let o=OwnerObservations::default();
        let scope=store.begin(a.identity(),o.clone()).unwrap();
        o.cancelled_and_joined(Instant::now());
        drop(scope);
        let last=store.view().unwrap().1.unwrap();
        assert_eq!(last.outcome,"cancelled_or_failed_after_join");
        assert!(last.lifecycle.cancel_to_join_ns.is_some());
        assert!(last.lifecycle.load_ns.is_none());
        assert!(last.measurement.is_none());
        let scope=store.begin(session(8).identity(),OwnerObservations::default()).unwrap();
        drop(scope); // no spawned/joined owner
        assert_eq!(store.view().unwrap().1.unwrap().identity,a.identity());
        let failed=session(9);
        let o=OwnerObservations::default();
        let scope=store.begin(failed.identity(),o.clone()).unwrap();
        o.joined(false);
        drop(scope);
        let last=store.view().unwrap().1.unwrap();
        assert_eq!(last.identity,failed.identity());
        assert_eq!(last.outcome,"local_generation_failed");
    }
    #[test]
    fn busy_reader_and_unknown_native_do_not_block_or_fabricate() {
        let store=ObservationStore::default();
        let _guard=store.0.lock().unwrap();
        let v=read(&store,||native(2),None);
        assert_eq!(v.phase(),"unknown");
        assert!(v.current_session.is_none());
        assert!(v.last_outcome.is_none());
    }
}
