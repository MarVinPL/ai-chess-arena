//! Local execution admission, not coordinator authority or applied evidence.
//! Stage A intentionally has no trusted memory estimate producer.
use crate::android_model_cache::DEFAULT_FREE_RESERVE_BYTES;
use crate::android_resource_preferences::{Limits, Preference};
use crate::android_resource_snapshot::SafetyEnergy;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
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
    }
    impl Gate {
        // Caller already owns the existing operation and credential permits.
        pub(crate) fn new() -> Result<Self, String> {
            Ok(Self {
                preferences: execution_snapshot()?,
                last_energy: None,
            })
        }
        pub(crate) fn reserve(&self) -> Result<u64, String> {
            disk_reserve(&self.preferences.limits)
        }
        pub(crate) fn verify(&mut self, operation: Operation, force: bool) -> Result<(), String> {
            verify_execution(&self.preferences, force)?;
            let now = Instant::now();
            if force
                || self
                    .last_energy
                    .is_none_or(|t| now.duration_since(t) >= Duration::from_secs(2))
            {
                let energy = crate::android_resource_snapshot::safety_energy()?;
                check(&self.preferences.limits, operation, energy)?;
                self.last_energy = Some(now);
            } else if !matches!(operation, Operation::Prepare | Operation::Reuse) {
                // Never reuse a transfer authorization for execution.
                check(&self.preferences.limits, operation, SafetyEnergy::default())?;
            }
            // Final revision check is the authorization linearization point.
            // No store mutex is held across engine or transport I/O.
            verify_execution(&self.preferences, false)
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
}
