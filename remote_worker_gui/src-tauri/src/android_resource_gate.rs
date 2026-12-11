//! Local execution admission, not coordinator authority or applied evidence.
//! No complete trusted memory estimate producer exists; execution fails closed.
use crate::android_model_cache::DEFAULT_FREE_RESERVE_BYTES;
use crate::android_resource_preferences::{Limits, Preference};
use crate::android_resource_snapshot::SafetyEnergy;

#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Operation {
    Prepare,
    Reuse,
    Load,
    Inference,
    Benchmark,
}

fn configured<T: Copy>(p: &Preference<T>) -> Result<T, String> {
    match p {
        Preference::Configured(v) => Ok(*v),
        _ => Err("Required resource reserve unknown".into()),
    }
}
fn optional<T: Copy>(p: &Preference<T>) -> Result<Option<T>, String> {
    match p {
        Preference::Configured(v) => Ok(Some(*v)),
        Preference::NotConfigured => Ok(None),
        Preference::Unknown => Err("Operator limit unknown".into()),
    }
}
pub(crate) fn disk_reserve(limits: &Limits) -> Result<u64, String> {
    Ok(configured(&limits.disk_reserve_bytes)?.max(DEFAULT_FREE_RESERVE_BYTES))
}
pub(crate) fn required_disk(reserve: u64, additional: u64) -> Result<u64, String> {
    reserve
        .checked_add(additional)
        .ok_or("Resource storage arithmetic overflow".into())
}
pub(crate) fn check(
    limits: &Limits,
    operation: Operation,
    energy: SafetyEnergy,
) -> Result<(), String> {
    disk_reserve(limits)?;
    if let Some(min) = optional(&limits.min_battery_percent)? {
        if !energy.battery_percent.is_some_and(|v| v >= min && v <= 100) {
            return Err("Battery limit unknown or exceeded".into());
        }
    }
    if let Some(max) = optional(&limits.max_thermal_status)? {
        if !energy.thermal_status.is_some_and(|v| v <= max && v <= 6) {
            return Err("Thermal limit unknown or exceeded".into());
        }
    }
    if optional(&limits.require_charging)? == Some(true) && energy.charging != Some(true) {
        return Err("Charging required but not verified".into());
    }
    if matches!(
        operation,
        Operation::Load | Operation::Inference | Operation::Benchmark
    ) {
        configured(&limits.ram_reserve_bytes)?;
        // Fixed current bridge policy, not a claim about actual getters.
        if optional(&limits.max_context_size)?.is_some_and(|v| v < 2048) {
            return Err("Native context exceeds operator limit".into());
        }
        if optional(&limits.max_threads)?.is_some_and(|v| v < 2) {
            return Err("Native threads exceed operator limit".into());
        }
        if optional(&limits.max_execution_ram_bytes)? == Some(0) {
            return Err("Positive execution memory prohibited".into());
        }
        return Err("Native memory estimate unknown (stage B required)".into());
    }
    Ok(())
}

// Local historical evidence only. These values cannot authorize another
// operation or substitute for observed runtime configuration or RAM proof.
use crate::android_resource_preferences::ExecutionPreferences;
use crate::android_runtime_observation::SessionIdentity;
use std::time::{Duration, Instant};

const CHECK_AGE_MS: u64 = 15_000;
const MAX_JSON_INTEGER: u64 = (1u64 << 53) - 1;
#[derive(Clone, Copy, Debug)]
struct CheckTime {
    wall_ms: u64,
    tick: Instant,
}
impl CheckTime {
    fn capture() -> Option<Self> {
        Some(Self {
            wall_ms: crate::android_update_coordinator::system_unix_ms().ok()?,
            tick: Instant::now(),
        })
        .filter(|v| v.wall_ms <= MAX_JSON_INTEGER)
    }
    fn fresh_at(&self, now: Self) -> bool {
        now.wall_ms
            .checked_sub(self.wall_ms)
            .is_some_and(|age| age < CHECK_AGE_MS)
            && now
                .tick
                .checked_duration_since(self.tick)
                .is_some_and(|age| age < Duration::from_millis(CHECK_AGE_MS))
    }
}
#[derive(Clone, Debug)]
struct EnergyCheck {
    operation: Operation,
    time: CheckTime,
    value: SafetyEnergy,
}

#[derive(Clone, Debug, serde::Serialize)]
pub(crate) struct DiskCheck {
    state: &'static str,
    effective_reserve_bytes: u64,
    additional_bytes: u64,
    required_bytes: u64,
    usable_bytes: u64,
    observed_at_ms: u64,
    #[serde(skip)]
    time: CheckTime,
}
impl DiskCheck {
    fn from_read(free: u64, reserve: u64, additional: u64, time: CheckTime) -> Option<Self> {
        let need = required_disk(reserve, additional).ok()?;
        if free < need
            || [free, reserve, additional, need]
                .iter()
                .any(|v| *v > MAX_JSON_INTEGER)
        {
            return None;
        }
        Some(Self {
            state: "checked",
            effective_reserve_bytes: reserve,
            additional_bytes: additional,
            required_bytes: need,
            usable_bytes: free,
            observed_at_ms: time.wall_ms,
            time,
        })
    }
    // Called with the value from the EXISTING final free-space read. Does
    // not perform a measurement, or weaken the caller's storage refusal.
    #[cfg(target_os = "android")]
    pub(crate) fn observe(free: u64, reserve: u64, additional: u64) -> Option<Self> {
        Self::from_read(free, reserve, additional, CheckTime::capture()?)
    }
}

#[derive(Clone, Debug, serde::Serialize)]
struct LimitCheck<T> {
    state: &'static str,
    desired: Preference<T>,
    observed: Option<T>,
}
fn not_applicable<T: Copy>(desired: &Preference<T>) -> LimitCheck<T> {
    LimitCheck {
        state: "not_applicable",
        desired: desired.clone(),
        observed: None,
    }
}
fn checked_optional<T: Copy>(desired: &Preference<T>, observed: Option<T>) -> LimitCheck<T> {
    match desired {
        Preference::Configured(_) => LimitCheck {
            state: "checked",
            desired: desired.clone(),
            observed,
        },
        Preference::NotConfigured => LimitCheck {
            state: "not_configured",
            desired: desired.clone(),
            observed: None,
        },
        // A successful Gate check cannot have reached this state.
        Preference::Unknown => LimitCheck {
            state: "unknown",
            desired: desired.clone(),
            observed: None,
        },
    }
}
#[derive(Clone, Debug, serde::Serialize)]
pub(crate) struct CheckedPreparation {
    schema_version: u32,
    policy_version: u32,
    owner_kind: &'static str,
    owner: SessionIdentity,
    operation: Operation,
    checked_revision: String,
    checked_at_ms: u64,
    energy_observed_at_ms: u64,
    disk: DiskCheck,
    desired_disk_reserve_bytes: Preference<u64>,
    min_battery_percent: LimitCheck<u8>,
    max_thermal_status: LimitCheck<u8>,
    require_charging: LimitCheck<bool>,
    ram_reserve_bytes: LimitCheck<u64>,
    max_execution_ram_bytes: LimitCheck<u64>,
    max_context_size: LimitCheck<u32>,
    max_threads: LimitCheck<u32>,
    #[serde(skip)]
    preferences: ExecutionPreferences,
    #[serde(skip)]
    checked_at: CheckTime,
    #[serde(skip)]
    energy_time: CheckTime,
}
impl CheckedPreparation {
    fn from_success(
        preferences: &ExecutionPreferences,
        owner: SessionIdentity,
        operation: Operation,
        energy: EnergyCheck,
        disk: DiskCheck,
        now: CheckTime,
    ) -> Option<Self> {
        // Only a fresh forced prepare/reuse boundary can produce evidence.
        // Re-run the pure predicates, never a native read or a cached sample.
        if !matches!(operation, Operation::Prepare | Operation::Reuse)
            || energy.operation != operation
            || disk.additional_bytes != 0
            || disk.effective_reserve_bytes != disk_reserve(&preferences.limits).ok()?
            || disk.usable_bytes < disk.required_bytes
            || !disk.time.fresh_at(now)
            || !energy.time.fresh_at(now)
            || !disk.time.fresh_at(energy.time)
            || check(&preferences.limits, operation, energy.value).is_err()
        {
            return None;
        }
        if owner.session_id.len() != 32
            || !owner
                .session_id
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || owner.model_id == 0
            || owner.version_id == 0
            || owner.decision_id == 0
            || !crate::android_model_cache::valid_digest(&owner.sha256)
            || !(4..=crate::android_model_cache::MAX_MODEL_BYTES).contains(&owner.size_bytes)
        {
            return None;
        }
        let l = &preferences.limits;
        let require_charging = match l.require_charging {
            Preference::Configured(false) => LimitCheck {
                state: "not_required",
                desired: l.require_charging.clone(),
                observed: None,
            },
            _ => checked_optional(&l.require_charging, energy.value.charging),
        };
        Some(Self {
            schema_version: 1,
            policy_version: 1,
            owner_kind: "preparation_operation",
            owner,
            operation,
            checked_revision: preferences.revision().to_owned(),
            checked_at_ms: now.wall_ms,
            energy_observed_at_ms: energy.time.wall_ms,
            disk,
            desired_disk_reserve_bytes: l.disk_reserve_bytes.clone(),
            min_battery_percent: checked_optional(
                &l.min_battery_percent,
                energy.value.battery_percent,
            ),
            max_thermal_status: checked_optional(
                &l.max_thermal_status,
                energy.value.thermal_status,
            ),
            require_charging,
            ram_reserve_bytes: not_applicable(&l.ram_reserve_bytes),
            max_execution_ram_bytes: not_applicable(&l.max_execution_ram_bytes),
            max_context_size: not_applicable(&l.max_context_size),
            max_threads: not_applicable(&l.max_threads),
            preferences: preferences.clone(),
            checked_at: now,
            energy_time: energy.time,
        })
    }
    pub(crate) fn belongs_to(&self, owner: &SessionIdentity) -> bool {
        &self.owner == owner
    }
    fn matches_at(&self, desired: &ExecutionPreferences, now: CheckTime) -> bool {
        self.preferences.same_revision(desired)
            && self.checked_at.fresh_at(now)
            && self.energy_time.fresh_at(now)
            && self.disk.time.fresh_at(now)
    }
}

#[derive(Debug, serde::Serialize)]
pub(crate) struct RevisionView {
    schema_version: u32,
    scope: &'static str,
    desired_revision: Option<String>,
    checked_revision: Option<String>,
    checked_state: &'static str,
    applied_revision: Option<String>,
    applied_state: &'static str,
    observed_at_ms: Option<u64>,
    last_preparation_check: Option<CheckedPreparation>,
}
impl RevisionView {
    pub(crate) fn unknown() -> Self {
        Self {
            schema_version: 1,
            scope: "local_preparation_history",
            desired_revision: None,
            checked_revision: None,
            checked_state: "unknown",
            applied_revision: None,
            applied_state: "unknown",
            observed_at_ms: None,
            last_preparation_check: None,
        }
    }
    pub(crate) fn project(
        history: Option<CheckedPreparation>,
        latest_attempt: impl FnOnce() -> bool,
        desired: Option<&ExecutionPreferences>,
        still_current: impl FnOnce(&ExecutionPreferences) -> bool,
    ) -> Self {
        let mut v = Self::unknown();
        let now = CheckTime::capture();
        v.observed_at_ms = now.map(|t| t.wall_ms);
        v.last_preparation_check = history;
        if let Some(desired) = desired {
            // Desired may have changed during the diagnostic read. A failed
            // fast revision/generation recheck never labels old data current.
            let matches = now.is_some_and(|t| {
                v.last_preparation_check
                    .as_ref()
                    .is_some_and(|h| h.matches_at(desired, t))
            });
            if still_current(desired) {
                v.desired_revision = Some(desired.revision().to_owned());
                if matches && latest_attempt() {
                    v.checked_revision = v.desired_revision.clone();
                    v.checked_state = "recent_preparation_history";
                }
            }
        }
        // There is deliberately no constructor for a positive applied value.
        v
    }
}

#[cfg(target_os = "android")]
pub(crate) mod platform {
    use super::*;
    use crate::android_resource_preferences::{
        execution_snapshot, verify_execution, ExecutionPreferences,
    };
    use std::time::{Duration, Instant};

    pub(crate) struct Gate {
        preferences: ExecutionPreferences,
        last_energy: Option<Instant>,
        forced_energy: Option<EnergyCheck>,
    }
    impl Gate {
        // Caller already owns the existing operation and credential permits.
        pub(crate) fn new() -> Result<Self, String> {
            Ok(Self {
                preferences: execution_snapshot()?,
                last_energy: None,
                forced_energy: None,
            })
        }
        pub(crate) fn reserve(&self) -> Result<u64, String> {
            disk_reserve(&self.preferences.limits)
        }
        pub(crate) fn verify(&mut self, operation: Operation, force: bool) -> Result<(), String> {
            self.forced_energy = None;
            verify_execution(&self.preferences, force)?;
            let now = Instant::now();
            let mut observed = None;
            if force
                || self
                    .last_energy
                    .is_none_or(|t| now.duration_since(t) >= Duration::from_secs(2))
            {
                let energy = crate::android_resource_snapshot::safety_energy()?;
                let sampled = CheckTime::capture();
                check(&self.preferences.limits, operation, energy)?;
                self.last_energy = Some(now);
                if force && matches!(operation, Operation::Prepare | Operation::Reuse) {
                    observed = sampled.map(|time| EnergyCheck {
                        operation,
                        time,
                        value: energy,
                    });
                }
            } else if !matches!(operation, Operation::Prepare | Operation::Reuse) {
                // Never reuse a transfer authorization for execution.
                check(&self.preferences.limits, operation, SafetyEnergy::default())?;
            }
            // Final revision check is the authorization linearization point.
            // No store mutex is held across engine or transport I/O.
            verify_execution(&self.preferences, false)?;
            self.forced_energy = observed;
            Ok(())
        }
        // Only after the caller has completed final reservation authorization
        // and the original storage check. A diagnostic failure is not a new
        // execution or cleanup decision. Never consume a cached energy value.
        pub(crate) fn checked_preparation(
            &mut self,
            operation: Operation,
            owner: Option<&SessionIdentity>,
            disk: Option<DiskCheck>,
        ) -> Option<CheckedPreparation> {
            let energy = self.forced_energy.take()?;
            let proof = CheckedPreparation::from_success(
                &self.preferences,
                owner?.clone(),
                operation,
                energy,
                disk?,
                CheckTime::capture()?,
            )?;
            verify_execution(&self.preferences, false).ok()?;
            Some(proof)
        }
        pub(crate) fn storage(&self, additional: u64) -> Result<(), String> {
            let need = required_disk(self.reserve()?, additional)?;
            if crate::android_model_cache::android_private_free_bytes()? < need {
                return Err("insufficient_storage: operator reserve".into());
            }
            Ok(())
        }
    }
}
#[cfg(test)]
pub(crate) fn synthetic_preparation(
    preferences: &ExecutionPreferences,
    owner: SessionIdentity,
) -> Option<CheckedPreparation> {
    let now = CheckTime::capture()?;
    let reserve = disk_reserve(&preferences.limits).ok()?;
    CheckedPreparation::from_success(
        preferences,
        owner,
        Operation::Reuse,
        EnergyCheck {
            operation: Operation::Reuse,
            time: now,
            value: SafetyEnergy {
                battery_percent: Some(80),
                charging: Some(true),
                thermal_status: Some(2),
            },
        },
        DiskCheck::from_read(reserve, reserve, 0, now)?,
        now,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    fn limits() -> Limits {
        Limits {
            ram_reserve_bytes: Preference::Configured(0),
            disk_reserve_bytes: Preference::Configured(0),
            max_execution_ram_bytes: Preference::NotConfigured,
            max_context_size: Preference::NotConfigured,
            max_threads: Preference::NotConfigured,
            min_battery_percent: Preference::NotConfigured,
            max_thermal_status: Preference::NotConfigured,
            require_charging: Preference::Configured(false),
        }
    }
    #[test]
    fn fixed_configuration_matches_current_bridge() {
        let bridge = include_str!("../../android/arena_llama_bridge.cpp");
        for text in [
            "params.n_ctx = 2048;",
            "params.n_threads = 2;",
            "params.n_threads_batch = 2;",
            "params.n_gpu_layers = 0;",
        ] {
            assert!(bridge.contains(text), "{text}");
        }
    }
    #[test]
    fn disk_floor_and_checked_addition() {
        let mut l = limits();
        assert_eq!(disk_reserve(&l).unwrap(), DEFAULT_FREE_RESERVE_BYTES);
        l.disk_reserve_bytes = Preference::Configured(DEFAULT_FREE_RESERVE_BYTES + 1);
        assert_eq!(disk_reserve(&l).unwrap(), DEFAULT_FREE_RESERVE_BYTES + 1);
        assert!(required_disk(u64::MAX, 1).is_err());
        l.disk_reserve_bytes = Preference::NotConfigured;
        assert!(disk_reserve(&l).is_err());
    }
    #[test]
    fn preparation_and_reuse_require_only_relevant_limits() {
        let mut l = limits();
        l.ram_reserve_bytes = Preference::Unknown;
        l.max_threads = Preference::Unknown;
        for op in [Operation::Prepare, Operation::Reuse] {
            assert!(check(&l, op, SafetyEnergy::default()).is_ok());
            l.require_charging = Preference::Unknown;
            assert!(check(&l, op, SafetyEnergy::default()).is_err());
            l.require_charging = Preference::Configured(false);
        }
    }
    #[test]
    fn energy_requires_actual_known_values_and_inclusive_limits() {
        let mut l = limits();
        l.min_battery_percent = Preference::Configured(20);
        l.max_thermal_status = Preference::Configured(3);
        l.require_charging = Preference::Configured(true);
        assert!(check(&l, Operation::Prepare, SafetyEnergy::default()).is_err());
        let mut e = SafetyEnergy {
            battery_percent: Some(20),
            charging: Some(true),
            thermal_status: Some(3),
        };
        assert!(check(&l, Operation::Reuse, e).is_ok());
        e.thermal_status = Some(4);
        assert!(check(&l, Operation::Reuse, e).is_err());
        e.thermal_status = Some(3);
        e.charging = Some(false);
        assert!(check(&l, Operation::Prepare, e).is_err());
    }
    #[test]
    fn all_execution_routes_deny_unproven_memory_and_incompatible_fixed_config() {
        for op in [Operation::Load, Operation::Inference, Operation::Benchmark] {
            let mut l = limits();
            assert!(check(&l, op, SafetyEnergy::default())
                .unwrap_err()
                .contains("memory estimate unknown"));
            l.max_execution_ram_bytes = Preference::Configured(0);
            assert!(check(&l, op, SafetyEnergy::default())
                .unwrap_err()
                .contains("prohibited"));
            l.max_threads = Preference::Configured(1);
            assert!(check(&l, op, SafetyEnergy::default())
                .unwrap_err()
                .contains("threads"));
            l.max_context_size = Preference::Configured(2047);
            assert!(check(&l, op, SafetyEnergy::default())
                .unwrap_err()
                .contains("context"));
        }
    }
    fn c2_owner() -> SessionIdentity {
        SessionIdentity {
            session_id: "1".repeat(32),
            model_id: 1,
            version_id: 2,
            decision_id: 3,
            sha256: "a".repeat(64),
            size_bytes: 4096,
        }
    }
    fn c2_snapshot() -> ExecutionPreferences {
        let mut l = limits();
        l.disk_reserve_bytes = Preference::Configured(0);
        l.min_battery_percent = Preference::Configured(20);
        l.max_thermal_status = Preference::Configured(3);
        l.require_charging = Preference::Configured(true);
        ExecutionPreferences::synthetic("a".repeat(32), 1, l)
    }
    fn c2_json(v: RevisionView) -> serde_json::Value {
        serde_json::to_value(v).unwrap()
    }
    #[test]
    fn c2_checked_values_are_not_applied_runtime_limits() {
        let prefs = c2_snapshot();
        let proof = synthetic_preparation(&prefs, c2_owner()).unwrap();
        assert!(proof.belongs_to(&c2_owner()));
        let mut wrong = c2_owner();
        wrong.decision_id += 1;
        assert!(!proof.belongs_to(&wrong));
        let v = c2_json(RevisionView::project(
            Some(proof),
            || true,
            Some(&prefs),
            |_| true,
        ));
        assert_eq!(v["desired_revision"], prefs.revision());
        assert_eq!(v["checked_revision"], prefs.revision());
        assert_eq!(v["checked_state"], "recent_preparation_history");
        assert!(v["applied_revision"].is_null());
        assert_eq!(v["applied_state"], "unknown");
        let p = &v["last_preparation_check"];
        assert_eq!(p["owner_kind"], "preparation_operation");
        assert_eq!(p["owner"]["session_id"], "1".repeat(32));
        assert_eq!(p["owner"]["decision_id"], 3);
        assert_eq!(p["operation"], "reuse");
        assert_eq!(
            p["disk"]["effective_reserve_bytes"],
            DEFAULT_FREE_RESERVE_BYTES
        );
        assert_eq!(p["disk"]["required_bytes"], DEFAULT_FREE_RESERVE_BYTES);
        assert_eq!(p["disk"]["usable_bytes"], DEFAULT_FREE_RESERVE_BYTES);
        assert_eq!(p["disk"]["additional_bytes"], 0);
        assert_eq!(p["desired_disk_reserve_bytes"]["value"], 0);
        assert_eq!(p["min_battery_percent"]["observed"], 80);
        assert_eq!(p["max_thermal_status"]["observed"], 2);
        assert_eq!(p["require_charging"]["observed"], true);
        for k in [
            "ram_reserve_bytes",
            "max_execution_ram_bytes",
            "max_context_size",
            "max_threads",
        ] {
            assert_eq!(p[k]["state"], "not_applicable");
            assert!(p[k]["observed"].is_null());
        }
        assert!(p.get("preferences").is_none());
        assert!(p.get("generation").is_none());
        assert!(p.get("source_url").is_none());
        assert!(p["checked_at_ms"].is_u64() && p["energy_observed_at_ms"].is_u64());
    }
    #[test]
    fn c2_refusal_no_proof_for_execution_or_unchecked_energy_disk() {
        let prefs = c2_snapshot();
        let now = CheckTime::capture().unwrap();
        let reserve = disk_reserve(&prefs.limits).unwrap();
        let disk = DiskCheck::from_read(reserve, reserve, 0, now).unwrap();
        assert!(DiskCheck::from_read(reserve - 1, reserve, 0, now).is_none());
        assert!(DiskCheck::from_read(u64::MAX, u64::MAX, 1, now).is_none());
        let good = SafetyEnergy {
            battery_percent: Some(20),
            charging: Some(true),
            thermal_status: Some(3),
        };
        for op in [Operation::Load, Operation::Inference, Operation::Benchmark] {
            assert!(check(&prefs.limits, op, good)
                .unwrap_err()
                .contains("memory estimate unknown"));
            assert!(CheckedPreparation::from_success(
                &prefs,
                c2_owner(),
                op,
                EnergyCheck {
                    operation: op,
                    time: now,
                    value: good
                },
                disk.clone(),
                now
            )
            .is_none());
        }
        for value in [
            SafetyEnergy::default(),
            SafetyEnergy {
                battery_percent: Some(19),
                ..good
            },
            SafetyEnergy {
                charging: Some(false),
                ..good
            },
            SafetyEnergy {
                thermal_status: Some(4),
                ..good
            },
        ] {
            assert!(CheckedPreparation::from_success(
                &prefs,
                c2_owner(),
                Operation::Reuse,
                EnergyCheck {
                    operation: Operation::Reuse,
                    time: now,
                    value
                },
                disk.clone(),
                now
            )
            .is_none());
        }
        assert!(CheckedPreparation::from_success(
            &prefs,
            c2_owner(),
            Operation::Prepare,
            EnergyCheck {
                operation: Operation::Reuse,
                time: now,
                value: good
            },
            disk.clone(),
            now
        )
        .is_none());
        let prepared = CheckedPreparation::from_success(
            &prefs,
            c2_owner(),
            Operation::Prepare,
            EnergyCheck {
                operation: Operation::Prepare,
                time: now,
                value: good,
            },
            disk.clone(),
            now,
        )
        .unwrap();
        assert_eq!(
            serde_json::to_value(prepared).unwrap()["operation"],
            "prepare"
        );
        let wrong_disk = DiskCheck::from_read(reserve + 1, reserve + 1, 0, now).unwrap();
        assert!(CheckedPreparation::from_success(
            &prefs,
            c2_owner(),
            Operation::Reuse,
            EnergyCheck {
                operation: Operation::Reuse,
                time: now,
                value: good
            },
            wrong_disk,
            now
        )
        .is_none());
        let mut bad_owner = c2_owner();
        bad_owner.session_id = "x".repeat(32);
        assert!(CheckedPreparation::from_success(
            &prefs,
            bad_owner,
            Operation::Reuse,
            EnergyCheck {
                operation: Operation::Reuse,
                time: now,
                value: good
            },
            disk.clone(),
            now
        )
        .is_none());
        // Unconfigured/no-required values never acquire a fictitious reading.
        let mut l = limits();
        l.min_battery_percent = Preference::NotConfigured;
        let prefs = ExecutionPreferences::synthetic("b".repeat(32), 2, l);
        let proof = synthetic_preparation(&prefs, c2_owner()).unwrap();
        let p = serde_json::to_value(proof).unwrap();
        assert_eq!(p["min_battery_percent"]["state"], "not_configured");
        assert_eq!(p["require_charging"]["state"], "not_required");
        assert!(p["min_battery_percent"]["observed"].is_null());
        assert!(p["require_charging"]["observed"].is_null());
    }
    #[test]
    fn c2_history_is_not_relabeled_after_revision_generation_or_attempt_changes() {
        let prefs = c2_snapshot();
        let proof = synthetic_preparation(&prefs, c2_owner()).unwrap();
        let changed = ExecutionPreferences::synthetic("b".repeat(32), 2, prefs.limits.clone());
        let same_revision_new_generation =
            ExecutionPreferences::synthetic(prefs.revision().into(), 2, prefs.limits.clone());
        for desired in [&changed, &same_revision_new_generation] {
            let v = c2_json(RevisionView::project(
                Some(proof.clone()),
                || true,
                Some(desired),
                |_| true,
            ));
            assert_eq!(v["desired_revision"], desired.revision());
            assert!(v["checked_revision"].is_null());
            assert_eq!(
                v["last_preparation_check"]["checked_revision"],
                prefs.revision()
            );
        }
        let v = c2_json(RevisionView::project(
            Some(proof.clone()),
            || false,
            Some(&prefs),
            |_| true,
        ));
        assert!(v["checked_revision"].is_null());
        assert_eq!(
            v["last_preparation_check"]["checked_revision"],
            prefs.revision()
        );
        let v = c2_json(RevisionView::project(
            Some(proof),
            || true,
            Some(&prefs),
            |_| false,
        ));
        assert!(
            v["desired_revision"].is_null()
                && v["checked_revision"].is_null()
                && v["applied_revision"].is_null()
        );
        assert_eq!(
            v["last_preparation_check"]["checked_revision"],
            prefs.revision()
        );
    }
    #[test]
    fn c2_original_times_bound_history_without_refresh() {
        let prefs = c2_snapshot();
        let proof = synthetic_preparation(&prefs, c2_owner()).unwrap();
        let t = proof.checked_at;
        let at = |ms| CheckTime {
            wall_ms: t.wall_ms + ms,
            tick: t.tick + Duration::from_millis(ms),
        };
        assert!(proof.matches_at(&prefs, t));
        assert!(proof.matches_at(&prefs, at(CHECK_AGE_MS - 1)));
        assert!(!proof.matches_at(&prefs, at(CHECK_AGE_MS)));
        assert!(!proof.matches_at(
            &prefs,
            CheckTime {
                wall_ms: t.wall_ms - 1,
                tick: t.tick
            }
        ));
        assert!(!proof.matches_at(
            &prefs,
            CheckTime {
                wall_ms: t.wall_ms,
                tick: t.tick - Duration::from_millis(1)
            }
        ));
        assert!(!proof.matches_at(
            &prefs,
            CheckTime {
                wall_ms: t.wall_ms,
                tick: t.tick + Duration::from_millis(CHECK_AGE_MS)
            }
        ));
        let mut old = proof;
        old.disk.time = CheckTime {
            wall_ms: t.wall_ms - CHECK_AGE_MS,
            tick: t.tick - Duration::from_millis(CHECK_AGE_MS),
        };
        assert!(!old.matches_at(&prefs, t));
    }
}
