//! Local execution admission, not coordinator authority or applied evidence.
//! #295 practical path (owner decision 21.12.2026): no complete memory-bound
//! proof exists. Execution is admitted only for small GGUF files when the
//! system reports enough free RAM *before* loading; otherwise the job fails
//! with a readable error. This is a pre-start check, not a hard RAM limit.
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

impl Operation {
    /// #1039: playing and preparing a model go on with the app hidden or the
    /// screen off. A speed measurement still needs the app on the screen.
    #[cfg_attr(not(target_os = "android"), allow(dead_code))]
    pub(crate) fn works_in_background(self) -> bool {
        !matches!(self, Operation::Benchmark)
    }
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
/// GGUF ceiling = phone model cache limit (#905). Whether a model fits is
/// decided by the free-RAM check below, not by a fixed "small model" size.
pub(crate) const MAX_SMALL_MODEL_BYTES: u64 = crate::android_model_cache::MAX_MODEL_BYTES;
/// Fixed runtime overhead for the current bridge (context 2048, KV cache,
/// compute buffers), plus `model / RUNTIME_OVERHEAD_MODEL_DIVISOR`.
pub(crate) const RUNTIME_OVERHEAD_BYTES: u64 = 512 * 1024 * 1024;
pub(crate) const RUNTIME_OVERHEAD_MODEL_DIVISOR: u64 = 8;
/// Floor for the operator's RAM reserve left to Android and other apps.
pub(crate) const MIN_RAM_RESERVE_BYTES: u64 = 512 * 1024 * 1024;
const MIB: u64 = 1024 * 1024;

/// One explicit pre-start memory read. `model_loaded` means this owner has
/// already opened the model, so it is not counted a second time.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct MemoryObservation {
    pub(crate) model_bytes: Option<u64>,
    pub(crate) available_bytes: Option<u64>,
    pub(crate) low_memory: Option<bool>,
    pub(crate) model_loaded: bool,
}

/// Estimated RAM for running a GGUF of `model_bytes` with the fixed bridge.
pub(crate) fn execution_estimate(model_bytes: u64) -> Option<u64> {
    model_bytes
        .checked_add(RUNTIME_OVERHEAD_BYTES)?
        .checked_add(model_bytes / RUNTIME_OVERHEAD_MODEL_DIVISOR)
}

fn mib(bytes: u64) -> u64 {
    bytes.div_ceil(MIB)
}

/// #905: RAM a model needs before it may start (estimate + minimal reserve),
/// shown on the "Pobierz" list. The operator's own reserve may be higher.
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
pub(crate) fn listing_ram_need(model_bytes: u64) -> Option<u64> {
    execution_estimate(model_bytes)?.checked_add(MIN_RAM_RESERVE_BYTES)
}

pub(crate) fn check_memory(limits: &Limits, memory: MemoryObservation) -> Result<(), String> {
    let reserve = configured(&limits.ram_reserve_bytes)?.max(MIN_RAM_RESERVE_BYTES);
    let model = memory
        .model_bytes
        .ok_or("memory_unknown: rozmiar modelu GGUF nieznany")?;
    if model == 0 {
        return Err("memory_unknown: pusty plik GGUF".into());
    }
    if model > MAX_SMALL_MODEL_BYTES {
        return Err(format!(
            "model_too_large: model {} MiB, limit pamięci modeli telefonu {} MiB",
            mib(model),
            mib(MAX_SMALL_MODEL_BYTES)
        ));
    }
    let estimate = execution_estimate(model).ok_or("Resource memory arithmetic overflow")?;
    if let Some(max) = optional(&limits.max_execution_ram_bytes)? {
        if estimate > max {
            return Err(format!(
                "insufficient_memory: szacunek {} MiB przekracza limit operatora {} MiB",
                mib(estimate),
                max / MIB
            ));
        }
    }
    if memory.model_loaded {
        // Already admitted and opened by this owner; mmap pages are counted
        // by the system now. Never re-count the same model.
        return Ok(());
    }
    let available = memory
        .available_bytes
        .ok_or("memory_unknown: Android nie podał wolnej RAM")?;
    match memory.low_memory {
        Some(false) => {}
        Some(true) => return Err("insufficient_memory: system zgłasza niski poziom RAM".into()),
        None => return Err("memory_unknown: brak stanu lowMemory".into()),
    }
    let need = estimate
        .checked_add(reserve)
        .ok_or("Resource memory arithmetic overflow")?;
    if available < need {
        return Err(format!(
            "insufficient_memory: wolne {} MiB, potrzeba {} MiB (model {} MiB + narzut + rezerwa {} MiB)",
            available / MIB,
            mib(need),
            mib(model),
            mib(reserve)
        ));
    }
    Ok(())
}

pub(crate) fn check(
    limits: &Limits,
    operation: Operation,
    energy: SafetyEnergy,
    memory: MemoryObservation,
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
        return check_memory(limits, memory);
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
            || check(&preferences.limits, operation, energy.value, MemoryObservation::default())
                .is_err()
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
        model_bytes: Option<u64>,
        model_loaded: bool,
    }
    impl Gate {
        // Caller already owns the existing operation and credential permits.
        pub(crate) fn new() -> Result<Self, String> {
            Ok(Self {
                preferences: execution_snapshot()?,
                last_energy: None,
                forced_energy: None,
                model_bytes: None,
                model_loaded: false,
            })
        }
        /// Size of the verified GGUF this owner is about to run.
        pub(crate) fn plan_model(&mut self, bytes: u64) -> Result<(), String> {
            if self.model_bytes.is_some_and(|planned| planned != bytes) {
                return Err("Inny model GGUF niż sprawdzony przed startem".into());
            }
            self.model_bytes = Some(bytes);
            Ok(())
        }
        /// The person's thread limit, for counts above 2.
        pub(crate) fn allows_threads(&self, threads: u32) -> bool {
            match self.preferences.limits.max_threads {
                Preference::Configured(max) => threads <= max,
                Preference::NotConfigured => true,
                Preference::Unknown => false,
            }
        }
        /// The bridge opened the planned model; stop re-counting it.
        pub(crate) fn mark_model_loaded(&mut self) {
            self.model_loaded = self.model_bytes.is_some();
        }
        fn memory(&self, operation: Operation) -> Result<MemoryObservation, String> {
            if matches!(operation, Operation::Prepare | Operation::Reuse) {
                return Ok(MemoryObservation::default());
            }
            let mut memory = MemoryObservation {
                model_bytes: self.model_bytes,
                model_loaded: self.model_loaded,
                ..MemoryObservation::default()
            };
            if !self.model_loaded {
                let system = crate::android_resource_snapshot::system_memory()?;
                memory.available_bytes = system.available_bytes;
                memory.low_memory = system.low_memory;
            }
            Ok(memory)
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
                let energy = crate::android_resource_snapshot::safety_energy(operation.works_in_background())?;
                let sampled = CheckTime::capture();
                check(&self.preferences.limits, operation, energy, self.memory(operation)?)?;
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
                check(
                    &self.preferences.limits,
                    operation,
                    SafetyEnergy::default(),
                    self.memory(operation)?,
                )?;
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

    #[test]
    fn only_a_speed_measurement_needs_the_app_on_the_screen() {
        for operation in [Operation::Load, Operation::Inference, Operation::Prepare, Operation::Reuse] {
            assert!(operation.works_in_background());
        }
        assert!(!Operation::Benchmark.works_in_background());
    }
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
            "params.n_threads = 4;",
            "params.n_threads_batch = 4;",
            "params.n_gpu_layers = 0;",
        ] {
            assert!(bridge.contains(text), "{text}");
        }
    }
    #[test]
    fn disk_floor_and_checked_addition() {
        let mut l = limits();
        assert_eq!(DEFAULT_FREE_RESERVE_BYTES, 3_000_000_000);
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
            assert!(check(&l, op, SafetyEnergy::default(), MemoryObservation::default()).is_ok());
            l.require_charging = Preference::Unknown;
            assert!(check(&l, op, SafetyEnergy::default(), MemoryObservation::default()).is_err());
            l.require_charging = Preference::Configured(false);
        }
    }
    #[test]
    fn energy_requires_actual_known_values_and_inclusive_limits() {
        let mut l = limits();
        l.min_battery_percent = Preference::Configured(20);
        l.max_thermal_status = Preference::Configured(3);
        l.require_charging = Preference::Configured(true);
        assert!(check(&l, Operation::Prepare, SafetyEnergy::default(), MemoryObservation::default()).is_err());
        let mut e = SafetyEnergy {
            battery_percent: Some(20),
            charging: Some(true),
            thermal_status: Some(3),
        };
        assert!(check(&l, Operation::Reuse, e, MemoryObservation::default()).is_ok());
        e.thermal_status = Some(4);
        assert!(check(&l, Operation::Reuse, e, MemoryObservation::default()).is_err());
        e.thermal_status = Some(3);
        e.charging = Some(false);
        assert!(check(&l, Operation::Prepare, e, MemoryObservation::default()).is_err());
    }
    #[test]
    fn all_execution_routes_deny_unproven_memory_and_incompatible_fixed_config() {
        for op in [Operation::Load, Operation::Inference, Operation::Benchmark] {
            let mut l = limits();
            assert!(check(&l, op, SafetyEnergy::default(), MemoryObservation::default())
                .unwrap_err()
                .contains("memory_unknown"));
            l.max_execution_ram_bytes = Preference::Configured(0);
            assert!(check(&l, op, SafetyEnergy::default(), MemoryObservation::default())
                .unwrap_err()
                .contains("prohibited"));
            l.max_threads = Preference::Configured(1);
            assert!(check(&l, op, SafetyEnergy::default(), MemoryObservation::default())
                .unwrap_err()
                .contains("threads"));
            l.max_context_size = Preference::Configured(2047);
            assert!(check(&l, op, SafetyEnergy::default(), MemoryObservation::default())
                .unwrap_err()
                .contains("context"));
        }
    }
    const GIB: u64 = 1024 * 1024 * 1024;
    fn ready(model: u64, available: u64) -> MemoryObservation {
        MemoryObservation {
            model_bytes: Some(model),
            available_bytes: Some(available),
            low_memory: Some(false),
            model_loaded: false,
        }
    }
    #[test]
    fn practical_path_admits_small_model_with_enough_free_ram() {
        let l = limits();
        let model = GIB;
        let need = execution_estimate(model).unwrap() + MIN_RAM_RESERVE_BYTES;
        for op in [Operation::Load, Operation::Inference, Operation::Benchmark] {
            assert!(check(&l, op, SafetyEnergy::default(), ready(model, need)).is_ok());
            let err = check(&l, op, SafetyEnergy::default(), ready(model, need - 1)).unwrap_err();
            assert!(err.starts_with("insufficient_memory"), "{err}");
        }
    }
    #[test]
    fn practical_path_operator_reserve_above_floor_is_honoured() {
        let mut l = limits();
        l.ram_reserve_bytes = Preference::Configured(2 * GIB);
        let need = execution_estimate(GIB).unwrap() + 2 * GIB;
        assert!(check_memory(&l, ready(GIB, need)).is_ok());
        assert!(check_memory(&l, ready(GIB, need - 1)).is_err());
        l.ram_reserve_bytes = Preference::NotConfigured;
        assert!(check_memory(&l, ready(GIB, u64::MAX)).is_err());
        l.ram_reserve_bytes = Preference::Unknown;
        assert!(check_memory(&l, ready(GIB, u64::MAX)).is_err());
    }
    #[test]
    fn listing_ram_need_is_estimate_plus_minimal_reserve() {
        assert_eq!(listing_ram_need(8 * GIB), Some(8 * GIB + RUNTIME_OVERHEAD_BYTES + GIB + MIN_RAM_RESERVE_BYTES));
        assert_eq!(listing_ram_need(u64::MAX), None);
    }
    #[test]
    fn practical_path_rejects_large_models_before_reading_ram() {
        let l = limits();
        assert!(check_memory(&l, ready(MAX_SMALL_MODEL_BYTES, u64::MAX)).is_ok());
        let err = check_memory(&l, ready(MAX_SMALL_MODEL_BYTES + 1, u64::MAX)).unwrap_err();
        assert!(err.starts_with("model_too_large"), "{err}");
        let mut loaded = ready(MAX_SMALL_MODEL_BYTES + 1, 0);
        loaded.model_loaded = true;
        assert!(check_memory(&l, loaded).unwrap_err().starts_with("model_too_large"));
    }
    #[test]
    fn practical_path_unknown_or_low_memory_fails_the_job() {
        let l = limits();
        let mut m = ready(GIB, u64::MAX);
        m.model_bytes = None;
        assert!(check_memory(&l, m).unwrap_err().starts_with("memory_unknown"));
        m = ready(0, u64::MAX);
        assert!(check_memory(&l, m).unwrap_err().starts_with("memory_unknown"));
        m = ready(GIB, u64::MAX);
        m.available_bytes = None;
        assert!(check_memory(&l, m).unwrap_err().starts_with("memory_unknown"));
        m = ready(GIB, u64::MAX);
        m.low_memory = None;
        assert!(check_memory(&l, m).unwrap_err().starts_with("memory_unknown"));
        m.low_memory = Some(true);
        assert!(check_memory(&l, m).unwrap_err().starts_with("insufficient_memory"));
    }
    #[test]
    fn practical_path_operator_execution_ceiling_and_loaded_model() {
        let mut l = limits();
        let estimate = execution_estimate(GIB).unwrap();
        l.max_execution_ram_bytes = Preference::Configured(estimate);
        assert!(check_memory(&l, ready(GIB, u64::MAX)).is_ok());
        l.max_execution_ram_bytes = Preference::Configured(estimate - 1);
        assert!(check_memory(&l, ready(GIB, u64::MAX)).unwrap_err().contains("limit operatora"));
        l.max_execution_ram_bytes = Preference::NotConfigured;
        // Once opened, the same model is not re-counted against free RAM.
        let mut loaded = ready(GIB, 0);
        loaded.low_memory = None;
        loaded.model_loaded = true;
        assert!(check_memory(&l, loaded).is_ok());
    }
    #[test]
    fn practical_path_estimate_overflow_is_refused() {
        assert!(execution_estimate(u64::MAX).is_none());
        assert_eq!(
            execution_estimate(8 * GIB),
            Some(8 * GIB + RUNTIME_OVERHEAD_BYTES + GIB)
        );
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
            assert!(check(&prefs.limits, op, good, MemoryObservation::default())
                .unwrap_err()
                .contains("memory_unknown"));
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
