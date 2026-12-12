//! Bounded local diagnostic state, sharing the executor's existing observations.
//! No collector, network, persistent journal, permission or execution authority.
use crate::android_model_lifecycle::{LifecycleMeasurements, MeasurementSample, OwnerObservations, OwnerOutcome};
use serde::Serialize;
use std::sync::{Arc, Mutex, OnceLock};
use std::sync::atomic::{AtomicU64, Ordering::SeqCst};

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
    effective_context_observed_at_ms: Option<u64>,
    native_revision: u64,
    bridge_observation_abi: u32,
    backend_source: Option<&'static str>,
}

impl NativeObservation {
    pub(crate) fn from_bridge(raw: [u64; 9], build_identity: Option<&str>) -> Option<Self> {
        if raw[8] & 1 != 0 { return None; }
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
            0 if raw[2..8].iter().all(|v| *v == 0) => None,
            1 if matches!(phase, "loaded" | "generating" | "unloading")
                && raw[2..7].iter().all(|v| (1..=u32::MAX as u64).contains(v)) => Some(EffectiveContext {
                    context_tokens: raw[2] as u32, batch_tokens: raw[3] as u32,
                    micro_batch_tokens: raw[4] as u32, threads: raw[5] as u32,
                    batch_threads: raw[6] as u32,
                }),
            _ => return None,
        };
        let effective_context_source = effective_context.as_ref().map(|_| "last_context_getters");
        let backend_source = build_identity.as_ref().map(|_| "compiled_cpu_policy");
        Some(Self { phase, configured_backend: build_identity.as_ref().map(|_| "llama.cpp-cpu"),
            build_identity, effective_context, effective_context_source,
            effective_context_observed_at_ms: (raw[7] > 0).then_some(raw[7]),
            native_revision: raw[8], bridge_observation_abi: 1, backend_source })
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

struct Active {
    identity: SessionIdentity,
    owner: OwnerObservations,
    // Single supervisor writer. Readers only get(), never initialize it.
    // None inside the completed cell means no actual join was observed.
    finished: OnceLock<Option<Arc<LastOutcome>>>,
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
    active: Option<Arc<Active>>,
    last: Option<Arc<LastOutcome>>,
    last_complete: Option<Arc<LastOutcome>>,
    #[cfg(any(target_os = "android", all(test, unix)))]
    last_preparation: Option<(u64, Arc<crate::android_resource_gate::CheckedPreparation>)>,
}
#[derive(Default)]
struct ObservationStore {
    state: Mutex<State>,
    gaps: AtomicU64,
    #[cfg(any(target_os = "android", all(test, unix)))]
    preparation_epoch: AtomicU64,
}
struct View {
    active: Option<ActiveView>,
    last: Option<Arc<LastOutcome>>,
    last_complete: Option<Arc<LastOutcome>>,
    revision: u64,
    gaps: u64,
}

fn fold_result(last: &mut Option<Arc<LastOutcome>>,
               complete: &mut Option<Arc<LastOutcome>>, result: &Option<Arc<LastOutcome>>) {
    if let Some(result) = result {
        *last = Some(result.clone());
        if result.measurement.is_some() {
            *complete = Some(result.clone());
        }
    }
}

impl ObservationStore {
    #[cfg(any(target_os = "android", all(test, unix)))]
    fn start_preparation(&self) -> Option<u64> {
        // Called under the existing exclusive local-operation permit.
        // Fence the previous attempt even if the diagnostic mutex is busy
        // or this attempt later fails. MAX is a permanent refusal sentinel.
        let prior=self.preparation_epoch.load(SeqCst);
        let next=prior.checked_add(1)?;
        self.preparation_epoch.compare_exchange(prior,next,SeqCst,SeqCst).ok()?;
        (next!=u64::MAX).then_some(next)
    }
    #[cfg(any(target_os = "android", all(test, unix)))]
    fn record_preparation(&self, epoch: Option<u64>,
        evidence: crate::android_resource_gate::CheckedPreparation) {
        let Some(epoch)=epoch else { return; };
        if let Ok(mut state)=self.state.try_lock() {
            if self.preparation_epoch.load(SeqCst)==epoch {
                state.last_preparation=Some((epoch,Arc::new(evidence)));
            }
        }
    }
    #[cfg(any(target_os = "android", all(test, unix)))]
    fn resource_revisions(&self, desired: Option<&crate::android_resource_preferences::ExecutionPreferences>,
        still_current: impl FnOnce(&crate::android_resource_preferences::ExecutionPreferences)->bool)
        -> crate::android_resource_gate::RevisionView {
        let historical=self.state.try_lock().ok().and_then(|state|state.last_preparation.clone());
        let epoch=historical.as_ref().map(|(e,_)|*e);
        crate::android_resource_gate::RevisionView::project(
            historical.map(|(_,h)|(*h).clone()),
            || epoch.is_some_and(|e| self.preparation_epoch.load(SeqCst)==e),
            desired,still_current)
    }

    fn begin(&self, identity: SessionIdentity, owner: OwnerObservations) -> Option<Scope<'_>> {
        let registration = (|| {
            let mut state = self.state.try_lock().ok()?;
            if state.revision == u64::MAX { return None; }
            if let Some(active) = state.active.clone() {
                let result = active.finished.get()?;
                let State { last, last_complete, .. } = &mut *state;
                fold_result(last, last_complete, result);
            }
            state.revision += 1;
            let active = Arc::new(Active { identity, owner, finished: OnceLock::new() });
            state.active = Some(active.clone());
            Some(Scope { active, _store: self })
        })();
        if registration.is_none() {
            // Diagnostics may miss an owner if registration contends; this
            // never delays execution. Expose the gap, never invent a result.
            self.gaps.fetch_add(1, SeqCst);
        }
        registration
    }
    fn view(&self) -> Option<View> {
        let state = self.state.try_lock().ok()?;
        let mut last = state.last.clone();
        let mut last_complete = state.last_complete.clone();
        let active = match &state.active {
            Some(a) => match a.finished.get() {
                Some(result) => {
                    fold_result(&mut last, &mut last_complete, result);
                    None
                }
                None => {
                    let view = ActiveView { identity: a.identity.clone(),
                        lifecycle: a.owner.snapshot(), join_state: a.owner.join_state() };
                    if a.finished.get().is_some() { return None; }
                    Some(view)
                }
            },
            None => None,
        };
        Some(View { active, last, last_complete, revision: state.revision,
            gaps: self.gaps.load(SeqCst) })
    }
}
struct Scope<'a> {
    active: Arc<Active>,
    _store: &'a ObservationStore,
}
impl Scope<'_> {
    fn finish(&mut self, measurement: Option<&MeasurementSample>, dropping: bool) {
        if self.active.finished.get().is_some() { return; }
        let owner = &self.active.owner;
        let join_state = owner.join_state();
        if join_state == 0 && !dropping { return; }
        let result = if join_state == 0 { None } else {
            let measurement = measurement.filter(|m| join_state == 1 && m.belongs_to(&self.active.identity))
                .map(MeasurementSample::local_observation);
            let outcome = match (join_state, measurement.is_some(), owner.outcome()) {
                (1, true, _) => "local_generation_completed",
                (2, _, _) => "local_generation_failed",
                (_, _, OwnerOutcome::Cancelled) => "local_generation_cancelled",
                (_, _, OwnerOutcome::Refused) => "local_generation_refused",
                (3, _, _) => "interrupted_cause_unknown",
                _ => "local_generation_failed",
            };
            Some(Arc::new(LastOutcome { identity: self.active.identity.clone(), outcome,
                observed_at_ms: crate::android_update_coordinator::system_unix_ms().ok(),
                lifecycle: owner.snapshot(), measurement }))
        };
        // Scope is owned by one supervisor. No reader holds a mutex here,
        // including a poisoned registry or a suspended diagnostic reader.
        let _ = self.active.finished.set(result);
    }
    fn complete(&mut self, measurement: Option<&MeasurementSample>) {
        self.finish(measurement, false);
    }
}
impl Drop for Scope<'_> {
    fn drop(&mut self) { self.finish(None, true); }
}

static STORE: ObservationStore = ObservationStore {
    state: Mutex::new(State { revision: 0, active: None, last: None, last_complete: None,
        #[cfg(any(target_os = "android", all(test, unix)))]
        last_preparation: None }),
    gaps: AtomicU64::new(0),
    #[cfg(any(target_os = "android", all(test, unix)))]
    preparation_epoch: AtomicU64::new(0),
};
static PROCESS_ID: OnceLock<Option<String>> = OnceLock::new();

// Separate from the native engine owner. Preparation has its own identity,
// not a fabricated loaded/generating MeasurementSession or lease token.
#[cfg(target_os = "android")]
pub(crate) struct PreparationRevisionScope {
    epoch: Option<u64>,
    owner: Option<SessionIdentity>,
}
#[cfg(target_os = "android")]
impl PreparationRevisionScope {
    pub(crate) fn begin(_permit: &crate::android_local_llama::LocalOperationPermit) -> Self {
        Self { epoch:STORE.start_preparation(), owner:None }
    }
    pub(crate) fn identity(&mut self, model: &crate::android_model_source::ApprovedGguf) -> Option<SessionIdentity> {
        self.epoch?;
        if self.owner.is_some() { return None; }
        let owner=SessionIdentity {session_id:crate::android_update_coordinator::random_nonce().ok()?,
            model_id:model.model_id,version_id:model.version_id,decision_id:model.decision_id,
            sha256:model.sha256.clone(),size_bytes:model.size_bytes};
        self.owner=Some(owner.clone());
        Some(owner)
    }
    pub(crate) fn complete(self, evidence: Option<crate::android_resource_gate::CheckedPreparation>) {
        if let Some(evidence)=evidence.filter(|proof|self.owner.as_ref().is_some_and(|id|proof.belongs_to(id))) {
            STORE.record_preparation(self.epoch,evidence);
        }
    }
}


pub(crate) struct LocalOwnerObservationScope(Option<Scope<'static>>);
impl LocalOwnerObservationScope {
    pub(crate) fn new(session: Option<&crate::android_model_lifecycle::MeasurementSession>,
                      owner: OwnerObservations) -> Self {
        Self(match session {
            Some(s) => STORE.begin(s.identity(), owner),
            None => { STORE.gaps.fetch_add(1, SeqCst); None }
        })
    }
    pub(crate) fn complete(&mut self, measurement: Option<&MeasurementSample>) {
        if let Some(scope) = &mut self.0 { scope.complete(measurement); }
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
    verified_digest_source: Option<&'static str>,
    last_outcome: Option<LastOutcome>,
    last_complete_measurement: Option<LastOutcome>,
    observation_gaps: u64,
    history_available: bool,
    observation_id: u64,
    scope: &'static str,
    // Never equate diagnostics with readiness or STOP proof.
    coordinator_readiness: Option<bool>,
    #[cfg(any(target_os = "android", all(test, unix)))]
    resource_revisions: crate::android_resource_gate::RevisionView,
    #[cfg(any(target_os = "android", all(test, unix)))]
    cache_observation: Option<crate::android_cache_observation::CacheObservation>,
    #[cfg(any(target_os = "android", all(test, unix)))]
    cache_observed_at_ms: Option<u64>,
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
    let stable = matches!((&before, &after), (Some(a), Some(b))
        if a.active == b.active && a.revision == b.revision && a.gaps == b.gaps);
    let mut owner_session_id = None;
    let mut current_session = None;
    let mut verified_digest = None;
    if stable {
        if let (Some(active), Some(n)) = (after.as_ref().and_then(|v| v.active.as_ref()), &native) {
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
    static OBSERVATION_ID: AtomicU64 = AtomicU64::new(0);
    RuntimeSnapshot { schema_version: 1, process_session_id,
        observation_id: OBSERVATION_ID.fetch_add(1, SeqCst), scope: "app_process",
        observation_gaps: store.gaps.load(SeqCst), history_available: after.is_some(),
        observed_at_ms: crate::android_update_coordinator::system_unix_ms().ok(),
        native, configuration_generation: owner_session_id.clone(), owner_session_id,
        current_session, verified_digest_source: verified_digest.as_ref().map(|_| "local_verified_owner"),
        verified_digest,
        last_outcome: after.as_ref().and_then(|v| v.last.as_deref().cloned()),
        last_complete_measurement: after.as_ref().and_then(|v| v.last_complete.as_deref().cloned()),
        coordinator_readiness: None,
        #[cfg(any(target_os = "android", all(test, unix)))]
        resource_revisions: crate::android_resource_gate::RevisionView::unknown(),
        #[cfg(any(target_os = "android", all(test, unix)))]
        cache_observation: None,
        #[cfg(any(target_os = "android", all(test, unix)))]
        cache_observed_at_ms: None }
}
#[cfg(any(target_os = "android", all(test, unix)))]
fn attach_cache_observation(snapshot: &mut RuntimeSnapshot,
        observation: Option<crate::android_cache_observation::CacheObservation>, now: Option<u64>) {
    // Separate point-in-time read, not atomic with the engine/Store view.
    // The registry has already checked monotonic age, watch and generation.
    // Do not renew verification time or attach it to the active engine.
    snapshot.cache_observed_at_ms = now;
    snapshot.cache_observation = observation.filter(|proof|
        now.is_some_and(|time| proof.valid_at_wall(time)));

}
#[cfg(all(test, any(target_os = "linux", target_os = "android")))]
pub(crate) fn synthetic_cache_projection(proof: Option<crate::android_cache_observation::CacheObservation>,
    wall: Option<u64>) -> serde_json::Value {
    let store=ObservationStore::default();
    let mut snapshot=read(&store,||None,None);
    attach_cache_observation(&mut snapshot,proof,wall);
    serde_json::to_value(snapshot).unwrap()
}

pub(crate) fn read_runtime_snapshot(query: impl FnOnce() -> Option<NativeObservation>) -> RuntimeSnapshot {
    let snapshot=read(&STORE, query,
        PROCESS_ID.get_or_init(|| crate::android_update_coordinator::random_nonce().ok()).clone());
    #[cfg(target_os = "android")]
    {
        use crate::android_resource_preferences::{execution_snapshot,verify_execution};
        let mut snapshot=snapshot;
        let desired=execution_snapshot().ok();
        // This is a separate historical observation, not correlated with
        // the engine's active owner or effective getters.
        snapshot.resource_revisions=STORE.resource_revisions(desired.as_ref(),
            |prefs|verify_execution(prefs,false).is_ok());
        let cache=crate::android_model_quic::android_gguf_cache_root().ok()
            .and_then(|root|crate::android_cache_observation::latest(&root));
        attach_cache_observation(&mut snapshot, cache,
            crate::android_update_coordinator::system_unix_ms().ok());
        snapshot
    }
    #[cfg(not(target_os = "android"))]
    snapshot
}

#[cfg(all(test, unix))]
pub(crate) fn with_busy_finalization_for_test(test: impl FnOnce() + Send) {
    let store = ObservationStore::default();
    let owner = OwnerObservations::default();
    let id = SessionIdentity { session_id: "synthetic".into(), model_id: 1, version_id: 2,
        decision_id: 3, sha256: "a".repeat(64), size_bytes: 4096 };
    let mut scope = store.begin(id, owner.clone()).unwrap();
    let lock = store.state.lock().unwrap();
    std::thread::scope(|threads| {
        let (done, receiver) = std::sync::mpsc::channel();
        threads.spawn(move || {
            owner.joined(true);
            scope.complete(None); // previously waited on this registry lock
            test();
            done.send(()).unwrap();
        });
        let result = receiver.recv_timeout(std::time::Duration::from_secs(3));
        drop(lock);
        assert!(result.is_ok(), "diagnostics delayed late STOP");
    });
    assert_eq!(store.view().unwrap().last.unwrap().outcome, "local_generation_failed");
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
        NativeObservation::from_bridge([phase,0,0,0,0,0,0,0,2], None)
    }
    fn sample(s: &MeasurementSession) -> MeasurementSample {
        s.sample("inference",16,NativeMeasurements::from_native([12,1,100,200,2,30,40,50,500],16).unwrap()).unwrap()
    }
    #[test]
    fn actual_context_and_build_are_not_declared_defaults() {
        let id = format!("{}:{}", "a".repeat(40), "b".repeat(64));
        let v = NativeObservation::from_bridge([3,1,2112,512,256,3,4,1234,2],Some(&id)).unwrap();
        assert_eq!(v.build_identity.as_deref(),Some(id.as_str()));
        assert_eq!(v.effective_context.unwrap().context_tokens,2112);
        assert_eq!(v.effective_context_observed_at_ms,Some(1234));
        assert_eq!(v.native_revision,2);
        assert!(NativeObservation::from_bridge([0,0,0,0,0,0,0,0,1],None).is_none());
        assert!(NativeObservation::from_bridge([0,1,1,1,1,1,1,0,2],None).is_none());
        assert!(NativeObservation::from_bridge([3,1,0,1,1,1,1,0,2],None).is_none());
        assert!(NativeObservation::from_bridge([3,0,1,0,0,0,0,0,2],None).is_none());
        assert!(NativeObservation::from_bridge([9,0,0,0,0,0,0,0,2],None).is_none());
        assert!(NativeObservation::from_bridge([0,0,0,0,0,0,0,0,2],Some("private/path")).unwrap().build_identity.is_none());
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
        let mut scope=store.begin(a.identity(),o.clone()).unwrap();
        assert!(store.begin(b.identity(),OwnerObservations::default()).is_none());
        // Completion without observed join cannot publish a sample or clear
        // the owner while its thread is still running.
        scope.complete(Some(&sample(&a)));
        assert!(store.view().unwrap().last.is_none());
        assert_eq!(store.view().unwrap().active.unwrap().identity,a.identity());
        o.loaded(Instant::now());
        o.cleaned(Instant::now());
        o.joined(true);
        scope.complete(Some(&sample(&a)));
        let last=store.view().unwrap().last.unwrap();
        assert_eq!(last.identity,a.identity());
        assert_eq!(last.outcome,"local_generation_completed");
        assert!(last.measurement.is_some());
        let json = serde_json::to_string(last.as_ref()).unwrap();
        assert!(!json.contains("huggingface.co"));
        assert!(!json.contains("source_url"));
        assert!(!json.contains("lease_token"));
        assert_eq!(serde_json::to_value(last.as_ref()).unwrap()["measurement"]["resources"], serde_json::Value::Null);
        let next=OwnerObservations::default();
        let mut scope_b=store.begin(b.identity(),next.clone()).unwrap();
        drop(scope); // old scope cannot overwrite new session
        assert_eq!(store.view().unwrap().active.unwrap().identity,b.identity());
        next.joined(true);
        scope_b.complete(Some(&sample(&a))); // cross-session sample rejected
        let last=store.view().unwrap().last.unwrap();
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
        let last=store.view().unwrap().last.unwrap();
        assert_eq!(last.outcome,"local_generation_cancelled");
        assert!(last.lifecycle.cancel_to_join_ns.is_some());
        assert!(last.lifecycle.load_ns.is_none());
        assert!(last.measurement.is_none());
        let scope=store.begin(session(8).identity(),OwnerObservations::default()).unwrap();
        drop(scope); // no spawned/joined owner
        assert_eq!(store.view().unwrap().last.unwrap().identity,a.identity());
        let failed=session(9);
        let o=OwnerObservations::default();
        let scope=store.begin(failed.identity(),o.clone()).unwrap();
        o.joined(false);
        drop(scope);
        let last=store.view().unwrap().last.unwrap();
        assert_eq!(last.identity,failed.identity());
        assert_eq!(last.outcome,"local_generation_failed");
    }
    #[test]
    fn busy_reader_and_unknown_native_do_not_block_or_fabricate() {
        let store=ObservationStore::default();
        let _guard=store.state.lock().unwrap();
        let v=read(&store,||native(2),None);
        assert_eq!(v.phase(),"unknown");
        assert!(v.current_session.is_none());
        assert!(v.last_outcome.is_none());
    }
    #[test]
    fn complete_sample_survives_error_refusal_and_cancellation() {
        let store = ObservationStore::default();
        for n in 1..=5 {
            let session = session(n);
            let owner = OwnerObservations::default();
            let mut scope = store.begin(session.identity(),owner.clone()).unwrap();
            match n {
                1 | 5 => { owner.joined(true); scope.complete(Some(&sample(&session))); }
                2 => { owner.joined(false); scope.complete(None); }
                3 => { owner.mark_outcome(OwnerOutcome::Refused); owner.joined(true); scope.complete(None); }
                _ => { owner.cancelled_and_joined(Instant::now()); scope.complete(None); }
            }
            let v=store.view().unwrap();
            assert_eq!(v.last.unwrap().identity.model_id,n);
            assert_eq!(v.last_complete.unwrap().identity.model_id,if n==5 {5} else {1});
            assert!(read(&store,||native(0),None).verified_digest.is_none());
        }
    }

    #[test]
    fn completion_and_drop_do_not_wait_for_busy_or_poisoned_registry() {
        for poison in [false,true] {
            let store = ObservationStore::default();
            let s=session(1);
            let owner=OwnerObservations::default();
            let mut scope=store.begin(s.identity(),owner.clone()).unwrap();
            let guard=store.state.lock().unwrap();
            owner.joined(true);
            scope.complete(Some(&sample(&s)));
            drop(scope);
            assert!(store.begin(session(2).identity(),OwnerObservations::default()).is_none());
            assert_eq!(store.gaps.load(SeqCst),1);
            drop(guard);
            if poison {
                let _ = std::panic::catch_unwind(|| {
                    let _held=store.state.lock().unwrap();
                    panic!("synthetic poison");
                });
                assert!(store.view().is_none());
                assert!(store.begin(session(3).identity(),OwnerObservations::default()).is_none());
            } else {
                assert_eq!(store.view().unwrap().last_complete.unwrap().identity,s.identity());
            }
        }
        let store=ObservationStore::default();
        let owner=OwnerObservations::default();
        let scope=store.begin(session(3).identity(),owner.clone()).unwrap();
        let active=scope.active.clone();
        let _ = std::panic::catch_unwind(|| {
            let _held=store.state.lock().unwrap();
            panic!("synthetic poison before finalization");
        });
        owner.interrupted_and_joined(Instant::now());
        drop(scope); // generic unwind cannot block on poisoned registry
        assert_eq!(active.finished.get().unwrap().as_ref().unwrap().outcome,
                   "interrupted_cause_unknown");
        assert!(!read(&store,||native(0),None).history_available);
    }

    #[cfg(unix)]
    #[test]
    fn early_stop_join_callback_persists_while_registry_is_busy() {
        use crate::android_native_stop_outbox::complete_joined_stop_observed;
        let store=ObservationStore::default();
        let owner=OwnerObservations::default();
        let scope=store.begin(session(1).identity(),owner.clone()).unwrap();
        let lock=store.state.lock().unwrap();
        std::thread::scope(|threads| {
            let (done,receiver)=std::sync::mpsc::channel();
            threads.spawn(move || {
                let started=Instant::now();
                let joined=std::thread::spawn(|| ());
                let result=complete_joined_stop_observed(joined,Ok(()),Ok("exact-stop".into()),
                    || owner.cancelled_and_joined(started), |request| {
                        assert_eq!(request,"exact-stop");
                        assert!(owner.snapshot().cancel_to_join_ns.is_some());
                        Ok(())
                    }).unwrap();
                assert_eq!(result,"exact-stop");
                drop(scope);
                done.send(()).unwrap();
            });
            let result=receiver.recv_timeout(std::time::Duration::from_secs(3));
            drop(lock);
            assert!(result.is_ok(), "diagnostic callback delayed STOP persistence");
        });
        assert_eq!(store.view().unwrap().last.unwrap().outcome,"local_generation_cancelled");
    }

    #[test]
    fn explicit_refusal_and_unknown_interruption_are_distinct() {
        let store=ObservationStore::default();
        let owner=OwnerObservations::default();
        let mut scope=store.begin(session(1).identity(),owner.clone()).unwrap();
        owner.mark_outcome(OwnerOutcome::Refused);
        owner.joined(true);
        scope.complete(None);
        assert_eq!(store.view().unwrap().last.unwrap().outcome,"local_generation_refused");
        let owner=OwnerObservations::default();
        let scope=store.begin(session(2).identity(),owner.clone()).unwrap();
        owner.interrupted_and_joined(Instant::now());
        drop(scope);
        assert_eq!(store.view().unwrap().last.unwrap().outcome,"interrupted_cause_unknown");
    }

    #[cfg(unix)]
    fn c2_preferences()->crate::android_resource_preferences::ExecutionPreferences{
        use crate::android_resource_preferences::{ExecutionPreferences,Limits,Preference};
        ExecutionPreferences::synthetic("a".repeat(32),1,Limits{
            disk_reserve_bytes:Preference::Configured(0),
            min_battery_percent:Preference::Configured(20),
            max_thermal_status:Preference::Configured(3),
            require_charging:Preference::Configured(true),
            ..Limits::default()
        })
    }
    #[cfg(unix)]
    #[test]
    fn c2_preparation_history_is_separate_from_native_owner_and_refused_attempt(){
        use crate::android_resource_gate::synthetic_preparation;
        let store=ObservationStore::default();
        let prefs=c2_preferences();
        let prep=session(1).identity();
        let first=store.start_preparation();
        let proof=synthetic_preparation(&prefs,prep.clone()).unwrap();
        store.record_preparation(first,proof.clone());
        let view=|s:&ObservationStore|serde_json::to_value(s.resource_revisions(Some(&prefs),|_|true)).unwrap();
        let v=view(&store);
        assert_eq!(v["checked_revision"],prefs.revision());
        assert_eq!(v["last_preparation_check"]["owner"]["session_id"],prep.session_id);
        let engine=session(2);
        let owner=OwnerObservations::default();
        let mut scope=store.begin(engine.identity(),owner.clone()).unwrap();
        owner.loaded(Instant::now());
        let mut native_snapshot=read(&store,||native(3),None);
        native_snapshot.resource_revisions=store.resource_revisions(Some(&prefs),|_|true);
        let json=serde_json::to_value(native_snapshot).unwrap();
        assert_eq!(json["current_session"]["model_id"],2);
        assert_eq!(json["resource_revisions"]["last_preparation_check"]["owner"]["model_id"],1);
        assert!(json["resource_revisions"]["applied_revision"].is_null());
        owner.mark_outcome(OwnerOutcome::Refused);owner.joined(true);scope.complete(None);
        assert_eq!(store.view().unwrap().last.unwrap().outcome,"local_generation_refused");
        let second=store.start_preparation();
        assert_ne!(first,second);
        store.record_preparation(first,proof.clone()); // late result ignored
        let v=view(&store);
        assert!(v["checked_revision"].is_null());
        assert_eq!(v["last_preparation_check"]["owner"]["session_id"],prep.session_id);
        // No success on the second attempt; history remains historical.
        assert!(v["applied_revision"].is_null());
        let restarted=ObservationStore::default();
        assert!(view(&restarted)["last_preparation_check"].is_null());
    }
    #[cfg(unix)]
    #[test]
    fn c2_attempt_fence_and_nonblocking_stop_ack_with_busy_registry(){
        use crate::android_resource_gate::synthetic_preparation;
        use crate::android_native_stop_outbox::complete_joined_stop_observed;
        let store=ObservationStore::default();let prefs=c2_preferences();
        let epoch=store.start_preparation();
        let proof=synthetic_preparation(&prefs,session(1).identity()).unwrap();
        store.record_preparation(epoch,proof.clone());
        let owner=OwnerObservations::default();
        let scope=store.begin(session(2).identity(),owner.clone()).unwrap();
        let lock=store.state.lock().unwrap();
        std::thread::scope(|threads|{
            let (done,receiver)=std::sync::mpsc::channel();
            let registry=&store;
            let prefs=&prefs;
            threads.spawn(move||{
                let next=registry.start_preparation();
                assert_ne!(next,epoch);
                registry.record_preparation(next,proof); // busy: cannot publish
                let v=serde_json::to_value(registry.resource_revisions(Some(prefs),|_|true)).unwrap();
                assert!(v["checked_revision"].is_null());
                let started=Instant::now();
                let result=complete_joined_stop_observed(std::thread::spawn(||()),Ok(()),Ok("c2-stop".into()),
                    ||owner.cancelled_and_joined(started),|request|{
                        assert_eq!(request,"c2-stop");Ok(())
                    }).unwrap();
                assert_eq!(result,"c2-stop");
                drop(scope);
                done.send(()).unwrap();
            });
            let result=receiver.recv_timeout(std::time::Duration::from_secs(3));
            drop(lock);
            assert!(result.is_ok(),"C2 diagnostics delayed STOP persistence");
        });
        let v=serde_json::to_value(store.resource_revisions(Some(&prefs),|_|true)).unwrap();
        assert!(v["checked_revision"].is_null());
        assert_eq!(v["last_preparation_check"]["owner"]["model_id"],1);
        assert_eq!(store.view().unwrap().last.unwrap().outcome,"local_generation_cancelled");
        store.preparation_epoch.store(u64::MAX-1,SeqCst);
        assert!(store.start_preparation().is_none());
        assert!(store.start_preparation().is_none());
    }

}
