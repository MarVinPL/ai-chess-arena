//! Fail-closed lifecycle gate for Android GGUF transfers and cache eviction.
//!
//! This pure policy code has NO filesystem effects, dispatch or Tauri command.
//! An authenticated coordinator snapshot is evidence, not a lease lock:
//! callers must serialize execution and recheck the coordinator immediately
//! before each future destructive operation. Restart/UNKNOWN stays blocked.
use crate::android_model_cache::{
    plan_storage_reclamation, valid_digest, CacheEntry, StoragePlan,
};

const MAX_EVIDENCE_AGE_MS: u64 = 30_000;
const MAX_CLOCK_SKEW_MS: u64 = 5_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum JobLifecycle {
    /// Coordinator hasn't reconciled restart/transport/session state.
    Unknown,
    /// A model is executing or an Arena assignment is still live.
    Running,
    /// STOP was requested but worker hasn't acknowledged checkpoint.
    StopRequested,
    /// STOP acknowledgement alone is NOT an Arena terminal commit.
    StopAcknowledged,
    /// Arena durably committed the final checkpoint and confirmed no job.
    IdleConfirmed,
}

#[derive(Debug, Clone)]
pub(crate) struct CoordinatorLeaseEvidence {
    pub(crate) state: JobLifecycle,
    pub(crate) checked_at_ms: u64,
    pub(crate) authenticated: bool,
    pub(crate) worker_matches: bool,
    pub(crate) active_job_id: Option<String>,
    pub(crate) assigned_model_sha256: Option<String>,
    pub(crate) update_hold: bool,
    pub(crate) pause_pending: bool,
    pub(crate) resume_pending: bool,
    /// Evidence that the relevant inference process/FD is closed.
    pub(crate) runtime_stopped: bool,
    /// All pending checkpoint/result receipts were durably finalized.
    pub(crate) checkpoint_finalized: bool,
    /// From a fresh, independent coordinator reconciliation after STOP.
    pub(crate) terminal_reconciled: bool,
}

fn evidence_fresh(e: &CoordinatorLeaseEvidence, now_ms: u64) -> bool {
    if !e.authenticated || !e.worker_matches
        || e.update_hold || e.pause_pending || e.resume_pending {
        return false;
    }
    if e.checked_at_ms > now_ms {
        e.checked_at_ms - now_ms <= MAX_CLOCK_SKEW_MS
    } else {
        now_ms - e.checked_at_ms <= MAX_EVIDENCE_AGE_MS
    }
}

/// Future download admission for the *exact* active job. This gate never
/// accepts an idle capability, a stale alias, or a stop-pending assignment.
/// It is necessary but NOT sufficient: the pinned registry entry, actual
/// free space and a serialized lease must also be checked.
pub(crate) fn model_download_gate(
    e: &CoordinatorLeaseEvidence, now_ms: u64, expected_sha256: &str,
) -> Result<(), String> {
    if !valid_digest(expected_sha256) || !evidence_fresh(e, now_ms) {
        return Err("Brak świeżego dowodu Areny dla modelu".into());
    }
    if e.state != JobLifecycle::Running
        || e.active_job_id.as_deref().is_none_or(|id| id.is_empty())
        || e.assigned_model_sha256.as_deref() != Some(expected_sha256) {
        return Err("Brak aktywnego przydziału tego GGUF".into());
    }
    Ok(())
}

/// Eviction is stricter than downloads. STOP/ACK, timeout, disconnected
/// engine, or simple process death do NOT prove a terminal checkpoint.
/// Even when idle, both runtime closure and independent Arena reconciliation
/// are required before any specific model can be considered for LRU.
pub(crate) fn model_eviction_gate(
    e: &CoordinatorLeaseEvidence, now_ms: u64,
) -> Result<(), String> {
    if !evidence_fresh(e, now_ms)
        || e.state != JobLifecycle::IdleConfirmed
        || e.active_job_id.is_some()
        || e.assigned_model_sha256.is_some()
        || !e.runtime_stopped
        || !e.checkpoint_finalized
        || !e.terminal_reconciled {
        return Err("Niepotwierdzone zakończenie zadania; cache GGUF chroniony".into());
    }
    Ok(())
}

/// Only produces a proposed LRU plan. It never deletes a file. Per-model
/// in_use/preserve flags are independently authoritative; global idle alone
/// must never override them or implicitly release a lease.
pub(crate) fn plan_safe_cache_reclamation(
    e: &CoordinatorLeaseEvidence,
    now_ms: u64,
    free_bytes: u64,
    incoming_bytes: u64,
    reserve_bytes: u64,
    entries: &[CacheEntry],
) -> Result<StoragePlan, String> {
    model_eviction_gate(e, now_ms)?;
    plan_storage_reclamation(free_bytes, incoming_bytes, reserve_bytes, entries)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::android_model_cache::DEFAULT_FREE_RESERVE_BYTES;
    const NOW: u64 = 1_000_000;
    fn idle() -> CoordinatorLeaseEvidence {
        CoordinatorLeaseEvidence {
            state: JobLifecycle::IdleConfirmed,
            checked_at_ms: NOW,
            authenticated: true, worker_matches: true,
            active_job_id: None, assigned_model_sha256: None,
            update_hold: false, pause_pending: false, resume_pending: false,
            runtime_stopped: true, checkpoint_finalized: true,
            terminal_reconciled: true,
        }
    }
    fn active() -> CoordinatorLeaseEvidence {
        let mut e = idle();
        e.state = JobLifecycle::Running;
        e.active_job_id = Some("game_12345678".into());
        e.assigned_model_sha256 = Some("a".repeat(64));
        e.runtime_stopped = false;
        e.checkpoint_finalized = false;
        e.terminal_reconciled = false;
        e
    }
    fn resource_reply() -> serde_json::Value {
        serde_json::json!({
            "authenticated": true, "source": "coordinator",
            "worker_id": "worker1", "nonce": "nonce1",
            "state": "resource_reserved", "reservation_id": "b".repeat(64),
            "purpose": "prepare_gguf", "checked_at_unix_ms": NOW,
            "expires_at_unix_ms": NOW + 300_000,
            "artifact": {"model_id": 1, "version_id": 2, "decision_id": 3,
                "size_bytes": 4096, "repo_id": "owner/model",
                "revision": "c".repeat(40), "source_path": "model.gguf",
                "sha256": "a".repeat(64), "license": "MIT", "scope": "PURE_AI"}
        })
    }

    #[test]
    fn manual_resource_gate_requires_exact_purpose_and_local_clearance() {
        let reply = resource_reply();
        let hold = ResourceReservation::parse(&reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(hold.reserved_operation_gate("prepare_gguf", NOW, true).is_ok());
        assert!(hold.reserved_operation_gate("benchmark", NOW, true).is_err());
        assert!(hold.reserved_operation_gate("prepare_gguf", NOW, false).is_err());
        assert!(hold.reserved_operation_gate("prepare_gguf", NOW + 300_000, true).is_err());
        let mut reply = reply;
        reply["purpose"] = serde_json::json!("benchmark");
        let hold = ResourceReservation::parse(&reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(hold.reserved_operation_gate("benchmark", NOW, true).is_ok());
        assert!(hold.reserved_operation_gate("prepare_gguf", NOW, true).is_err());
    }

    #[test]
    fn preparation_requires_idle_and_exact_fresh_resource() {
        let reply = resource_reply();
        let hold = ResourceReservation::parse(&reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(hold.preparation_gate(NOW, &idle()).is_ok());
        assert!(hold.preparation_gate(NOW, &active()).is_err());
        assert!(hold.preparation_gate(NOW + 31_000, &idle()).is_err());
        assert!(ResourceReservation::parse(&reply, "worker2", "nonce1", NOW).is_err());
        assert!(ResourceReservation::parse(&reply, "worker1", "nonce2", NOW).is_err());
        let mut blocked = idle();
        blocked.update_hold = true;
        assert!(hold.preparation_gate(NOW, &blocked).is_err());
        let mut changed = reply.clone();
        changed["artifact"]["decision_id"] = serde_json::json!(4);
        let other = ResourceReservation::parse(&changed, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(!hold.same_binding(&other));
        changed["purpose"] = serde_json::json!("benchmark");
        let benchmark = ResourceReservation::parse(&changed, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(benchmark.preparation_gate(NOW, &idle()).is_err());
        changed["artifact"]["source_path"] = serde_json::json!("../model.gguf");
        assert!(ResourceReservation::parse(&changed, "worker1", "nonce1", NOW).is_err());
    }

    #[test]
    fn cleanup_evidence_requires_verified_bytes_and_absent_partial() {
        let _serial = crate::android_model_runtime_guard::MODEL_RUNTIME_TEST_LOCK.lock().unwrap();
        let window = crate::android_model_runtime_guard::begin_exclusive_update().unwrap();
        use sha2::{Digest, Sha256};
        let bytes = b"GGUFtest-model";
        let digest = crate::hexfmt::hex(Sha256::digest(bytes));
        let root = std::env::temp_dir().join(format!("arena-cleanup-proof-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let mut reply = resource_reply();
        reply["artifact"]["sha256"] = serde_json::json!(digest);
        reply["artifact"]["size_bytes"] = serde_json::json!(bytes.len());
        let hold = ResourceReservation::parse(&reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        let target = root.join(format!("{digest}.gguf"));
        let partial = root.join(format!("{digest}.gguf.partial"));
        assert!(PreparationCleanupEvidence::after_joined_success(&hold, &root, &window).is_err());
        std::fs::write(&target, bytes).unwrap();
        std::fs::write(&partial, b"partial").unwrap();
        assert!(PreparationCleanupEvidence::after_joined_success(&hold, &root, &window).is_err());
        std::fs::remove_file(&partial).unwrap();
        let (proof, estimate, _observation) = PreparationCleanupEvidence::after_joined_success(&hold, &root, &window).unwrap();
        let estimate=serde_json::to_value(estimate).unwrap();
        assert_eq!(estimate["state"],"unknown");
        assert!(estimate["partial_payloads"].is_null());
        assert!(estimate["additional_peak_bytes"].is_null());
        assert!(proof.matches(&hold));
        let fixture = crate::android_memory_estimate::tests::supported_fixture();
        let fixture_digest = crate::hexfmt::hex(Sha256::digest(&fixture));
        let mut fixture_reply = resource_reply();
        fixture_reply["artifact"]["sha256"] = serde_json::json!(fixture_digest);
        fixture_reply["artifact"]["size_bytes"] = serde_json::json!(fixture.len());
        let fixture_hold = ResourceReservation::parse(&fixture_reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        let fixture_path = root.join(format!("{fixture_digest}.gguf"));
        std::fs::write(&fixture_path, fixture).unwrap();
        let (fixture_proof, fixture_estimate, _observation) = PreparationCleanupEvidence::after_joined_success(&fixture_hold, &root, &window).unwrap();
        assert!(fixture_proof.matches(&fixture_hold));
        assert!(!fixture_proof.matches(&hold));
        let value = serde_json::to_value(fixture_estimate).unwrap();
        assert_eq!(value["sha256"], fixture_digest);
        assert_eq!(value["partial_payloads"]["tensor_payload_bytes"], 808);
        assert_eq!(value["state"], "unknown");
        assert!(value["runtime_overhead_bytes"].is_null());
        reply["reservation_id"] = serde_json::json!("e".repeat(64));
        let other = ResourceReservation::parse(&reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(!proof.matches(&other));
        std::fs::write(&target, b"GGUFbad").unwrap();
        assert!(PreparationCleanupEvidence::after_joined_success(&hold, &root, &window).is_err());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn streaming_checks_are_bounded_but_publication_is_fresh() {
        let hold = ResourceReservation::parse(&resource_reply(), "worker1", "nonce1", NOW).unwrap().unwrap();
        let mut gate = PreparationReauthorization::new(hold.clone());
        let tick = std::time::Instant::now();
        let mut calls = 0;
        for i in 0..1000 {
            gate.check(false, tick + std::time::Duration::from_millis(i),
                |_| { calls += 1; Ok(hold.clone()) }, || Ok(idle()), || Ok(NOW)).unwrap();
        }
        assert_eq!(calls, 1);
        gate.check(false, tick + std::time::Duration::from_secs(2),
            |_| { calls += 1; Ok(hold.clone()) }, || Ok(idle()), || Ok(NOW)).unwrap();
        assert_eq!(calls, 2);
        assert!(gate.check(true, tick + std::time::Duration::from_millis(2001),
            |_| { calls += 1; Err("revoked".into()) }, || Ok(idle()), || Ok(NOW)).is_err());
        assert_eq!(calls, 3);
        assert!(gate.check(false, tick + std::time::Duration::from_millis(2002),
            |_| panic!("sticky denial"), || Ok(idle()), || Ok(NOW)).is_err());
        let mut gate = PreparationReauthorization::new(hold.clone());
        gate.check(false, tick, |_| Ok(hold.clone()), || Ok(idle()), || Ok(NOW)).unwrap();
        assert!(gate.check(false, tick, |_| panic!("cached"), || Ok(active()), || Ok(NOW)).is_err());
        let mut gate = PreparationReauthorization::new(hold.clone());
        gate.check(false, tick, |_| Ok(hold.clone()), || Ok(idle()), || Ok(NOW)).unwrap();
        assert!(gate.check(false, tick, |_| panic!("cached"), || Ok(idle()), || Ok(NOW + 300_000)).is_err());
    }

    #[test]
    fn reauthorization_is_bound_and_denial_is_sticky() {
        let reply = resource_reply();
        let initial = ResourceReservation::parse(&reply, "worker1", "nonce1", NOW).unwrap().unwrap();
        let mut gate = PreparationReauthorization::new(initial.clone());
        assert!(gate.check(true, std::time::Instant::now(), |_| Ok(initial.clone()), || Ok(idle()), || Ok(NOW)).is_ok());
        let mut changed = reply.clone();
        changed["reservation_id"] = serde_json::json!("d".repeat(64));
        let other = ResourceReservation::parse(&changed, "worker1", "nonce1", NOW).unwrap().unwrap();
        assert!(gate.check(true, std::time::Instant::now(), |_| Ok(other), || Ok(idle()), || Ok(NOW)).is_err());
        assert!(gate.check(true, std::time::Instant::now(), |_| panic!("revoked transfer must not retry"), || Ok(idle()), || Ok(NOW)).is_err());
        let mut gate = PreparationReauthorization::new(initial.clone());
        assert!(gate.check(true, std::time::Instant::now(), |_| Err("offline".into()), || Ok(idle()), || Ok(NOW)).is_err());
        assert!(gate.check(true, std::time::Instant::now(), |_| Ok(initial.clone()), || Ok(idle()), || Ok(NOW)).is_err());
        let mut gate = PreparationReauthorization::new(initial.clone());
        assert!(gate.check(true, std::time::Instant::now(), |_| Ok(initial.clone()), || Ok(active()), || Ok(NOW)).is_err());
    }

    #[test]
    fn exact_running_assignment_can_only_pass_download_gate() {
        let e = active();
        assert!(model_download_gate(&e, NOW, &"a".repeat(64)).is_ok());
        assert!(model_download_gate(&e, NOW, &"b".repeat(64)).is_err());
        assert!(model_download_gate(&idle(), NOW, &"a".repeat(64)).is_err());
        assert!(model_eviction_gate(&e, NOW).is_err());
    }
    #[test]
    fn stop_request_and_ack_never_authorize_eviction_or_transfer() {
        for state in [JobLifecycle::StopRequested, JobLifecycle::StopAcknowledged] {
            let mut e = active();
            e.state = state;
            assert!(model_eviction_gate(&e, NOW).is_err());
            assert!(model_download_gate(&e, NOW, &"a".repeat(64)).is_err());
        }
    }
    #[test]
    fn unknown_and_stale_evidence_always_fail_closed() {
        let mut e = idle();
        e.state = JobLifecycle::Unknown;
        assert!(model_eviction_gate(&e, NOW).is_err());
        e.state = JobLifecycle::IdleConfirmed;
        assert!(model_eviction_gate(&e, NOW + 30_001).is_err());
        assert!(model_eviction_gate(&e, NOW - 5_001).is_err());
        assert!(model_eviction_gate(&e, NOW + 30_000).is_ok());
    }
    #[test]
    fn identity_hold_pause_resume_and_missing_reconciliation_block() {
        let valid = idle();
        assert!(model_eviction_gate(&valid, NOW).is_ok());
        for change in 0..8 {
            let mut e = valid.clone();
            match change {
                0 => e.authenticated = false,
                1 => e.worker_matches = false,
                2 => e.update_hold = true,
                3 => e.pause_pending = true,
                4 => e.resume_pending = true,
                5 => e.runtime_stopped = false,
                6 => e.checkpoint_finalized = false,
                _ => e.terminal_reconciled = false,
            }
            assert!(model_eviction_gate(&e, NOW).is_err());
        }
    }
    #[test]
    fn idle_without_empty_assignment_is_not_safe() {
        let mut e = idle();
        e.active_job_id = Some("game_12345678".into());
        assert!(model_eviction_gate(&e, NOW).is_err());
        e.active_job_id = None;
        e.assigned_model_sha256 = Some("a".repeat(64));
        assert!(model_eviction_gate(&e, NOW).is_err());
    }
    #[test]
    fn eviction_planner_never_selects_active_or_preserved_gguf() {
        let gib = 1024 * 1024 * 1024;
        let entries = [
            CacheEntry {digest:"a".repeat(64),size_bytes:4*gib,last_used_ms:1,in_use:true,preserve:false},
            CacheEntry {digest:"b".repeat(64),size_bytes:3*gib,last_used_ms:2,in_use:false,preserve:true},
            CacheEntry {digest:"c".repeat(64),size_bytes:5*gib,last_used_ms:3,in_use:false,preserve:false},
        ];
        let plan = plan_safe_cache_reclamation(&idle(), NOW, 13*gib, 8*gib,
            DEFAULT_FREE_RESERVE_BYTES, &entries).unwrap();
        assert_eq!(plan.delete_digests, vec!["c".repeat(64)]);
        assert_eq!(plan.still_missing_bytes, 0);
        assert!(plan_safe_cache_reclamation(&active(), NOW, 13*gib, 8*gib,
            DEFAULT_FREE_RESERVE_BYTES, &entries).is_err());
    }
}

/// Coordinator resource authorization, deliberately distinct from inference.
#[derive(Clone, Debug)]
pub(crate) struct ResourceReservation {
    worker: String,
    id: String,
    purpose: String,
    artifact: serde_json::Value,
    checked: u64,
    expires: u64,
}

impl ResourceReservation {
    pub(crate) fn id(&self) -> &str { &self.id }
    pub(crate) fn purpose(&self) -> &str { &self.purpose }

    pub(crate) fn parse(
        body: &serde_json::Value, worker: &str, nonce: &str, now: u64,
    ) -> Result<Option<Self>, String> {
        let err = || "Invalid resource authorization".to_owned();
        if body["authenticated"].as_bool() != Some(true)
            || body["source"].as_str() != Some("coordinator")
            || body["worker_id"].as_str() != Some(worker)
            || body["nonce"].as_str() != Some(nonce) {
            return Err(err());
        }
        if body["state"].as_str() == Some("no_reservation") {
            if body.as_object().is_some_and(|o| o.len() == 5) { return Ok(None); }
            return Err(err());
        }
        if body["state"].as_str() != Some("resource_reserved") { return Err(err()); }
        let string = |key: &str| body[key].as_str().map(str::to_owned).ok_or_else(err);
        let id = string("reservation_id")?;
        let purpose = string("purpose")?;
        if !valid_digest(&id) || !matches!(purpose.as_str(), "prepare_gguf" | "benchmark") {
            return Err(err());
        }
        let artifact = body["artifact"].clone();
        let fields = artifact.as_object().ok_or_else(err)?;
        if fields.len() != 10
            || ["model_id", "version_id", "decision_id", "size_bytes"].iter()
                .any(|k| artifact[*k].as_u64().unwrap_or(0) == 0)
            || ["repo_id", "revision", "source_path", "sha256", "license", "scope"].iter()
                .any(|k| artifact[*k].as_str().is_none_or(|v| v.trim().is_empty()))
            || artifact["scope"].as_str() != Some("PURE_AI") {
            return Err(err());
        }
        let hold = Self { worker: worker.into(), id, purpose, artifact,
            checked: body["checked_at_unix_ms"].as_u64().ok_or_else(err)?,
            expires: body["expires_at_unix_ms"].as_u64().ok_or_else(err)? };
        hold.fresh(now)?;
        hold.approved_model()?;
        Ok(Some(hold))
    }

    fn fresh(&self, now: u64) -> Result<(), String> {
        if self.checked > now.saturating_add(MAX_CLOCK_SKEW_MS)
            || now.saturating_sub(self.checked) > MAX_EVIDENCE_AGE_MS
            || self.expires <= now || self.expires <= self.checked
            || self.expires - self.checked > 900_000 {
            return Err("Stale resource authorization".into());
        }
        Ok(())
    }

    pub(crate) fn same_binding(&self, other: &Self) -> bool {
        self.worker == other.worker && self.id == other.id
            && self.purpose == other.purpose && self.artifact == other.artifact
            && self.expires == other.expires && other.checked >= self.checked
    }

    fn approved_model(&self) -> Result<crate::android_model_source::ApprovedGguf, String> {
        use crate::android_model_source::{ApprovedGguf, validate_model_source};
        let field = |key: &str| self.artifact[key].as_str().unwrap_or("");
        let safe = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'));
        let repo = field("repo_id");
        let parts: Vec<_> = repo.split('/').collect();
        if parts.len() != 2 || !parts.iter().all(|v| safe(v))
            || !safe(field("revision")) || !safe(field("source_path")) {
            return Err("Invalid resource source".into());
        }
        let approved = ApprovedGguf {
            model_id: self.artifact["model_id"].as_u64().unwrap_or(0),
            version_id: self.artifact["version_id"].as_u64().unwrap_or(0),
            decision_id: self.artifact["decision_id"].as_u64().unwrap_or(0),
            sha256: field("sha256").into(),
            size_bytes: self.artifact["size_bytes"].as_u64().unwrap_or(0),
            source_url: format!("https://huggingface.co/{}/resolve/{}/{}",
                repo, field("revision"), field("source_path")),
        };
        validate_model_source(&approved)?;
        Ok(approved)
    }

    // The authenticated resource snapshot has already checked coordinator
    // assignment blockers, admission and credential in one DB transaction.
    // Local checks supplement that authority; they never establish release.
    pub(crate) fn reserved_operation_gate(
        &self, purpose: &str, now: u64, local_clear: bool,
    ) -> Result<crate::android_model_source::ApprovedGguf, String> {
        self.fresh(now)?;
        if !matches!(purpose, "prepare_gguf" | "benchmark")
            || self.purpose != purpose || !local_clear {
            return Err("Resource operation blocked".into());
        }
        self.approved_model()
    }

    pub(crate) fn preparation_gate(&self, now: u64, local: &CoordinatorLeaseEvidence)
        -> Result<crate::android_model_source::ApprovedGguf, String> {
        self.fresh(now)?;
        if self.purpose != "prepare_gguf" {
            return Err("Not a preparation reservation".into());
        }
        model_eviction_gate(local, now)?;
        self.approved_model()
    }
}

/// A denied transfer cannot regain authorization in the same attempt.
pub(crate) struct PreparationReauthorization {
    current: ResourceReservation,
    revoked: bool,
    last_refresh: Option<std::time::Instant>,
}
impl PreparationReauthorization {
    pub(crate) fn new(current: ResourceReservation) -> Self {
        Self { current, revoked: false, last_refresh: None }
    }

    pub(crate) fn check_reserved(
        &mut self, purpose: &str, force: bool, tick: std::time::Instant,
        refresh: impl FnOnce(&ResourceReservation) -> Result<ResourceReservation, String>,
        local: impl FnOnce() -> Result<(), String>,
        now: impl FnOnce() -> Result<u64, String>,
    ) -> Result<(), String> {
        if self.revoked { return Err("Resource operation revoked".into()); }
        self.revoked = true;
        if force || self.last_refresh.is_none_or(|last|
            tick.checked_duration_since(last).is_none_or(|age| age >= std::time::Duration::from_secs(2))) {
            let next = refresh(&self.current)?;
            if !self.current.same_binding(&next) { return Err("Resource reservation changed".into()); }
            self.current = next;
            self.last_refresh = Some(tick);
        }
        local()?;
        self.current.reserved_operation_gate(purpose, now()?, true)?;
        self.revoked = false;
        Ok(())
    }

    pub(crate) fn check(
        &mut self,
        force: bool,
        tick: std::time::Instant,
        refresh: impl FnOnce(&ResourceReservation) -> Result<ResourceReservation, String>,
        local: impl FnOnce() -> Result<CoordinatorLeaseEvidence, String>,
        now: impl FnOnce() -> Result<u64, String>,
    ) -> Result<(), String> {
        if self.revoked { return Err("Preparation transfer revoked".into()); }
        // Latch denial before any external operation, including panic.
        self.revoked = true;
        // Limit streaming checks to one remote request per two seconds.
        // Publication and initial admission always bypass this short cache.
        let refresh_due = force || self.last_refresh.is_none_or(|last|
            tick.checked_duration_since(last).is_none_or(|age| age >= std::time::Duration::from_secs(2)));
        if refresh_due {
            let next = refresh(&self.current)?;
            if !self.current.same_binding(&next) {
                return Err("Preparation reservation changed".into());
            }
            self.current = next;
            self.last_refresh = Some(tick);
        }
        let evidence = local()?;
        self.current.preparation_gate(now()?, &evidence)?;
        self.revoked = false;
        Ok(())
    }
}

/// Local evidence only: never a coordinator receipt or permission to release.
#[derive(Debug)]
pub(crate) struct PreparationCleanupEvidence {
    worker: String,
    reservation_id: String,
    sha256: String,
    artifact: serde_json::Value,
}
impl PreparationCleanupEvidence {
    // Called only after successful joined transport and private cache readback.
    pub(crate) fn after_joined_success(
        hold: &ResourceReservation, root: &std::path::Path,
        window: &crate::android_model_runtime_guard::ExclusiveUpdateGate,
    ) -> Result<(Self, crate::android_memory_estimate::MemoryEstimate,
        Option<crate::android_cache_observation::Candidate<'static>>), String> {
        if hold.purpose != "prepare_gguf" { return Err("Wrong resource purpose".into()); }
        let approved = hold.approved_model()?;
        crate::android_model_download::verify_partial_absent(root, &approved.sha256)?;
        let (mut file, shared) = crate::android_model_cache::open_cached(root, &approved.sha256)?
            .ok_or("Published GGUF unavailable")?;
        let before = file.metadata().map_err(|_| "GGUF readback metadata unavailable")?;
        // The cache observation describes the private cache only; a shared file
        // is verified here directly.
        let observation = if shared {
            if !crate::android_model_cache::verify_model(&mut file, approved.size_bytes, &approved.sha256)
                .map_err(|_| "GGUF readback failed")? { return Err("GGUF readback failed".into()); }
            None
        } else {
            crate::android_cache_observation::verify_joined_readback(window.cache_mutation(), root, &approved, &mut file, &before)?
        };
        let estimate = crate::android_memory_estimate::after_verified_readback(&mut file, &before, &approved);
        if estimate.readback_changed() { return Err("GGUF changed during readback".into()); }
        // Keep cleanup identity separate from the optional memory analysis.
        Ok((Self { worker: hold.worker.clone(), reservation_id: hold.id.clone(),
            sha256: approved.sha256, artifact: hold.artifact.clone() }, estimate, observation))
    }

    pub(crate) fn matches(&self, hold: &ResourceReservation) -> bool {
        hold.purpose == "prepare_gguf" && self.worker == hold.worker
            && self.reservation_id == hold.id && self.artifact == hold.artifact
            && hold.artifact["sha256"].as_str() == Some(self.sha256.as_str())
    }
}

/// Version 1 of the common native measurement ABI. All durations are nanoseconds.
/// Generated includes sampled EOG; decoded counts successful single-token evaluations.
#[derive(Clone, Debug, serde::Serialize)]
pub(crate) struct NativeMeasurements {
    pub(crate) schema_version: u32,
    pub(crate) prompt_tokens: u64,
    pub(crate) decoded_tokens: u64,
    pub(crate) prompt_ns: u64,
    pub(crate) decode_ns: u64,
    pub(crate) generated_tokens: u64,
    pub(crate) sampling_ns: u64,
    pub(crate) context_init_ns: u64,
    pub(crate) tokenize_ns: u64,
    pub(crate) generation_total_ns: u64,
}
impl NativeMeasurements {
    pub(crate) fn from_native(raw: [u64; 9], max_tokens: u64) -> Result<Self, String> {
        let [prompt_tokens, decoded_tokens, prompt_ns, decode_ns, generated_tokens,
             sampling_ns, context_init_ns, tokenize_ns, generation_total_ns] = raw;
        let measured = [prompt_ns, decode_ns, sampling_ns, context_init_ns, tokenize_ns]
            .into_iter().try_fold(0u64, u64::checked_add);
        if !(1..=1024).contains(&prompt_tokens) || !(1..=64).contains(&max_tokens)
            || !(1..=max_tokens).contains(&generated_tokens) || decoded_tokens > generated_tokens
            || (decoded_tokens == 0 && decode_ns != 0)
            || generation_total_ns == 0 || measured.is_none_or(|sum| sum > generation_total_ns) {
            return Err("Invalid native measurements".into());
        }
        Ok(Self { schema_version: 1, prompt_tokens, decoded_tokens, prompt_ns, decode_ns,
            generated_tokens, sampling_ns, context_init_ns, tokenize_ns, generation_total_ns })
    }
}

#[cfg(test)]
#[test]
fn native_measurements_validate_counts_and_phase_times() {
    let good = [12, 31, 100, 200, 32, 30, 40, 50, 500];
    assert!(NativeMeasurements::from_native(good, 32).is_ok());
    assert!(NativeMeasurements::from_native([12, 0, 100, 0, 1, 30, 40, 50, 250], 16).is_ok());
    for (index, bad) in [(0, 0), (0, 1025), (1, 33), (4, 0), (4, 33), (8, 419), (8, 0), (2, u64::MAX)] {
        let mut raw = good;
        raw[index] = bad;
        assert!(NativeMeasurements::from_native(raw, 32).is_err());
    }
    assert!(NativeMeasurements::from_native(good, 16).is_err());
}

// Local sample envelope only; persistence and publication belong to a later stage.
#[derive(Clone)]
pub(crate) struct MeasurementSession {
    model: crate::android_model_source::ApprovedGguf,
    session_id: String,
}

#[derive(Clone, Debug, serde::Serialize)]
pub(crate) struct MeasurementSample {
    schema_version: u32,
    session_id: String,
    sample_id: String,
    model_id: u64,
    version_id: u64,
    decision_id: u64,
    sha256: String,
    workload: &'static str,
    runtime: RuntimeParameters,
    runtime_source: &'static str,
    native_observation: Option<crate::android_runtime_observation::NativeObservation>,
    measurements: NativeMeasurements,
    lifecycle: LifecycleMeasurements,
    resources: Option<crate::android_resource_snapshot::ResourceSnapshot>,
}

#[derive(Clone, Debug, serde::Serialize)]
struct RuntimeParameters {
    backend: &'static str,
    context_tokens: u32,
    batch_tokens: u32,
    micro_batch_tokens: u32,
    threads: u32,
    batch_threads: u32,
    gpu_layers: u32,
    sampling: &'static str,
    max_tokens: u64,
}

impl MeasurementSession {
    pub(crate) fn new(model: &crate::android_model_source::ApprovedGguf) -> Result<Self, String> {
        crate::android_model_source::validate_model_source(model)?;
        Ok(Self { model: model.clone(), session_id: crate::android_update_coordinator::random_nonce()? })
    }

    pub(crate) fn identity(&self) -> crate::android_runtime_observation::SessionIdentity {
        crate::android_runtime_observation::SessionIdentity {
            session_id: self.session_id.clone(), model_id: self.model.model_id,
            version_id: self.model.version_id, decision_id: self.model.decision_id,
            sha256: self.model.sha256.clone(), size_bytes: self.model.size_bytes,
        }
    }

    pub(crate) fn sample(&self, workload: &'static str, max_tokens: u64, measurements: NativeMeasurements)
        -> Result<MeasurementSample, String> {
        if !matches!((workload, max_tokens), ("inference", 1..=16) | ("chess_fixed_v1", 32))
            || measurements.generated_tokens > max_tokens {
            return Err("Invalid measurement workload or token budget".into());
        }
        Ok(MeasurementSample {
            schema_version: 1, session_id: self.session_id.clone(),
            sample_id: crate::android_update_coordinator::random_nonce()?,
            model_id: self.model.model_id, version_id: self.model.version_id,
            decision_id: self.model.decision_id, sha256: self.model.sha256.clone(),
            workload, runtime: RuntimeParameters {
                backend: "llama.cpp-cpu", context_tokens: 2048, batch_tokens: 1024,
                micro_batch_tokens: 1024, threads: 2, batch_threads: 2, gpu_layers: 0,
                sampling: "greedy", max_tokens,
            }, runtime_source: "configured_defaults", native_observation: None,
            measurements, lifecycle: LifecycleMeasurements::default(), resources: None,
        })
    }
}

#[cfg(test)]
#[test]
fn measurement_samples_preserve_admission_and_unique_identity() {
    let model = crate::android_model_source::ApprovedGguf {
        model_id: 7, version_id: 8, decision_id: 9, sha256: "a".repeat(64),
        size_bytes: 4096, source_url: format!("https://huggingface.co/a/b/resolve/{}/m.gguf", "1".repeat(40)),
    };
    let session = MeasurementSession::new(&model).unwrap();
    let metrics = || NativeMeasurements::from_native([12, 1, 100, 200, 2, 30, 40, 50, 500], 16).unwrap();
    let a = serde_json::to_value(session.sample("inference", 16, metrics()).unwrap()).unwrap();
    let b = serde_json::to_value(session.sample("chess_fixed_v1", 32, metrics()).unwrap()).unwrap();
    assert_eq!(a["session_id"], b["session_id"]);
    assert_ne!(a["sample_id"], b["sample_id"]);
    assert_eq!(a["decision_id"], 9);
    assert_eq!(a["model_id"], 7);
    assert_eq!(a["version_id"], 8);
    assert_eq!(a["sha256"], model.sha256);
    assert_eq!(a["runtime"]["max_tokens"], 16);
    assert_eq!(a["measurements"]["generated_tokens"], 2);
    assert!(a["resources"].is_null());
    for key in ["load_ns", "cleanup_ns", "cancel_to_join_ns"] { assert!(a["lifecycle"][key].is_null()); }
    assert!(session.sample("inference", 1, metrics()).is_err());
    let mut invalid = model;
    invalid.decision_id = 0;
    assert!(MeasurementSession::new(&invalid).is_err());
}

// Observations only: never a release or quiescence proof.
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize)]
pub(crate) struct LifecycleMeasurements {
    pub(crate) load_ns: Option<u64>,
    pub(crate) cleanup_ns: Option<u64>,
    pub(crate) cancel_to_join_ns: Option<u64>,
}
pub(crate) fn elapsed_ns(start: std::time::Instant) -> Option<u64> {
    u64::try_from(start.elapsed().as_nanos()).ok()
}
impl MeasurementSample {
    pub(crate) fn observe_native(&mut self, value: Option<crate::android_runtime_observation::NativeObservation>) {
        self.native_observation = value;
    }
    pub(crate) fn local_observation(&self) -> Self {
        let mut copy = self.clone();
        // Keep resource samples solely in the existing opt-in collector.
        copy.resources = None;
        copy
    }
    pub(crate) fn belongs_to(&self, identity: &crate::android_runtime_observation::SessionIdentity) -> bool {
        self.session_id == identity.session_id && self.model_id == identity.model_id
            && self.version_id == identity.version_id && self.decision_id == identity.decision_id
            && self.sha256 == identity.sha256
    }
    pub(crate) fn observe_owner(&mut self, lifecycle: LifecycleMeasurements,
        resources: Option<crate::android_resource_snapshot::ResourceSnapshot>) {
        self.lifecycle = lifecycle;
        self.resources = resources;
    }
}

// Observations only. Each timing has one writer (the owner, then the
// joiner); readers never hold a lock that can delay cleanup or STOP.
#[derive(Default)]
struct OwnerTiming {
    load: std::sync::atomic::AtomicU64,
    cleanup: std::sync::atomic::AtomicU64,
    cancel_to_join: std::sync::atomic::AtomicU64,
    join: std::sync::atomic::AtomicU8,
    outcome: std::sync::atomic::AtomicU8,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub(crate) enum OwnerOutcome {
    Unknown = 0, Refused = 1, Cancelled = 2,
}
#[derive(Clone, Default)]
pub(crate) struct OwnerObservations(std::sync::Arc<OwnerTiming>);
impl OwnerObservations {
    fn timing(slot: &std::sync::atomic::AtomicU64, started: std::time::Instant) {
        use std::sync::atomic::Ordering::SeqCst;
        // Zero is absent; even a measured zero-duration phase is present.
        slot.store(elapsed_ns(started).and_then(|v| v.checked_add(1)).unwrap_or(0), SeqCst);
    }
    pub(crate) fn snapshot(&self) -> LifecycleMeasurements {
        use std::sync::atomic::Ordering::SeqCst;
        LifecycleMeasurements {
            load_ns: self.0.load.load(SeqCst).checked_sub(1),
            cleanup_ns: self.0.cleanup.load(SeqCst).checked_sub(1),
            cancel_to_join_ns: self.0.cancel_to_join.load(SeqCst).checked_sub(1),
        }
    }
    pub(crate) fn loaded(&self, started: std::time::Instant) {
        Self::timing(&self.0.load, started);
    }
    pub(crate) fn cleaned(&self, started: std::time::Instant) {
        Self::timing(&self.0.cleanup, started);
    }
    pub(crate) fn mark_outcome(&self, outcome: OwnerOutcome) {
        // First known cause wins; a generic cleanup must not overwrite it.
        let _ = self.0.outcome.compare_exchange(0, outcome as u8,
            std::sync::atomic::Ordering::SeqCst, std::sync::atomic::Ordering::SeqCst);
    }
    pub(crate) fn outcome(&self) -> OwnerOutcome {
        match self.0.outcome.load(std::sync::atomic::Ordering::SeqCst) {
            1 => OwnerOutcome::Refused, 2 => OwnerOutcome::Cancelled, _ => OwnerOutcome::Unknown,
        }
    }
    pub(crate) fn interrupted_and_joined(&self, started: std::time::Instant) {
        Self::timing(&self.0.cancel_to_join, started);
        self.0.join.store(3, std::sync::atomic::Ordering::SeqCst);
    }
    pub(crate) fn cancelled_and_joined(&self, started: std::time::Instant) {
        self.mark_outcome(OwnerOutcome::Cancelled);
        self.interrupted_and_joined(started);
    }
    pub(crate) fn joined(&self, success: bool) {
        self.0.join.store(if success { 1 } else { 2 }, std::sync::atomic::Ordering::SeqCst);
    }
    pub(crate) fn join_state(&self) -> u8 {
        self.0.join.load(std::sync::atomic::Ordering::SeqCst)
    }
}

#[cfg(any(target_os = "android", test))]
pub(crate) struct ObservedOwner<T> {
    value: Option<T>,
    observations: OwnerObservations,
}
#[cfg(any(target_os = "android", test))]
impl<T> ObservedOwner<T> {
    pub(crate) fn new(value: T, observations: OwnerObservations) -> Self {
        Self { value: Some(value), observations }
    }
}
#[cfg(any(target_os = "android", test))]
impl<T> std::ops::Deref for ObservedOwner<T> {
    type Target = T;
    fn deref(&self) -> &T { self.value.as_ref().expect("live observed owner") }
}
#[cfg(any(target_os = "android", test))]
impl<T> Drop for ObservedOwner<T> {
    fn drop(&mut self) {
        let started = std::time::Instant::now();
        drop(self.value.take());
        self.observations.cleaned(started);
    }
}

#[cfg(test)]
#[test]
fn lifecycle_error_path_records_cleanup_without_inventing_cancel_or_load() {
    let obs = OwnerObservations::default();
    let fail = || -> Result<(), ()> {
        let _owner = ObservedOwner::new((), obs.clone());
        Err(())
    };
    assert!(fail().is_err());
    let sample = serde_json::to_value(obs.snapshot()).unwrap();
    assert!(sample["cleanup_ns"].is_u64());
    assert!(sample["load_ns"].is_null());
    assert!(sample["cancel_to_join_ns"].is_null());
}
