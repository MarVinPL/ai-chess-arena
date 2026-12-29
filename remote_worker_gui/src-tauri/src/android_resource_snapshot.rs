//! Dynamic, local-only observations. No background worker or network transport.

use serde::Serialize;

#[derive(Clone, Debug, Serialize)]
pub(crate) struct ResourceSnapshot {
    schema_version: u32,
    active: Option<bool>,
    sample_id: String,
    observed_at_ms: u64,
    sample_window_ms: Option<u64>,
    system_ram_available_bytes: Option<u64>,
    process_pss_bytes: Option<u64>,
    system_cpu_busy_percent: Option<f64>,
    process_cpu_percent_of_one_core: Option<f64>,
    app_storage_available_bytes: Option<u64>,
    swap_total_bytes: Option<u64>,
    swap_free_bytes: Option<u64>,
    battery_percent: Option<u8>,
    charging: Option<bool>,
    thermal_status: Option<u8>,
    battery_temperature_c: Option<f64>,
    thermal_headroom: Option<f64>,
}

/// Android's thermal headroom: 0.0 is cool, 1.0 the severe throttling
/// threshold, above it the phone is overheated. NaN means not supported.
#[cfg(any(target_os = "android", test))]
fn thermal_headroom_value(raw: f32) -> Option<f64> {
    (0.0..=10.0)
        .contains(&raw)
        .then(|| (f64::from(raw) * 1_000.0).round() / 1_000.0)
}

/// Android reports tenths of a degree Celsius. The range is the one which the
/// Arena accepts, so a broken sensor gives no reading instead of a refused report.
#[cfg(any(target_os = "android", test))]
fn battery_celsius(tenths: i32) -> Option<f64> {
    (-400..=1_200)
        .contains(&tenths)
        .then(|| f64::from(tenths) / 10.0)
}

#[cfg(any(target_os = "android", test))]
fn system_busy(previous: [u64; 8], current: [u64; 8]) -> Option<f64> {
    let mut all: u64 = 0;
    let mut idle: u64 = 0;
    for (index, (start, end)) in previous.into_iter().zip(current).enumerate() {
        let delta = end.checked_sub(start)?;
        all = all.checked_add(delta)?;
        if index == 3 || index == 4 {
            idle = idle.checked_add(delta)?;
        }
    }
    (all > 0).then(|| 100.0 * (all - idle) as f64 / all as f64)
}

#[cfg(any(target_os = "android", test))]
fn swap_bytes(contents: &str, key: &str) -> Option<u64> {
    let value = contents.lines().find_map(|line| line.strip_prefix(key))?;
    let mut fields = value.split_whitespace();
    let kib = fields.next()?.parse::<u64>().ok()?;
    if fields.next()? == "kB" && fields.next().is_none() {
        kib.checked_mul(1024)
    } else {
        None
    }
}

#[cfg(any(target_os = "android", test))]
fn interval_ms(active: bool) -> u64 {
    if active {
        15_000
    } else {
        60_000
    }
}

#[cfg(any(target_os = "android", test))]
fn sample_is_fresh(active: bool, now_ms: u64, previous_ms: u64) -> bool {
    now_ms
        .checked_sub(previous_ms)
        .is_some_and(|age| age < interval_ms(active))
}

#[cfg(any(target_os = "android", all(test, unix)))]
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct SafetyEnergy {
    pub(crate) battery_percent: Option<u8>,
    pub(crate) charging: Option<bool>,
    pub(crate) thermal_status: Option<u8>,
}

/// #1039: with the screen off the app is not in the foreground, so background
/// work (a move, a model download) also goes on while the "Działaj w tle"
/// service runs. Everything else still needs the app on the screen.
#[cfg(any(target_os = "android", test))]
fn may_read_energy(foreground: bool, background_work: bool, service_runs: impl FnOnce() -> bool) -> bool {
    foreground || (background_work && service_runs())
}

#[cfg(target_os = "android")]
pub(crate) fn safety_energy(background_work: bool) -> Result<SafetyEnergy, String> {
    platform::safety_energy(background_work)
}

/// System RAM as Android reports it right now (#295 practical pre-start check).
#[cfg(target_os = "android")]
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct SystemMemory {
    pub(crate) available_bytes: Option<u64>,
    pub(crate) low_memory: Option<bool>,
}

#[cfg(target_os = "android")]
pub(crate) fn system_memory() -> Result<SystemMemory, String> {
    platform::system_memory()
}

#[cfg(target_os = "android")]
mod platform {
    use super::*;
    use crate::android_hardware_profile::platform::{
        memory_bytes, optional, system_service, with_android_context,
    };
    use jni::{objects::JValue, Env};
    use std::{
        fs::File,
        io::{BufRead, BufReader, Read},
        sync::Mutex,
        time::{Instant, SystemTime, UNIX_EPOCH},
    };

    struct TimedSample {
        started: Instant,
        previous_ticks: Option<[u64; 8]>,
        process_cpu_ms: Option<u64>,
        value: ResourceSnapshot,
    }

    struct State {
        opted_in: bool,
        last: Option<TimedSample>,
    }

    static STATE: Mutex<State> = Mutex::new(State {
        opted_in: false,
        last: None,
    });

    pub(super) fn set_enabled(enabled: bool) -> Result<(), String> {
        let mut state = STATE.lock().map_err(|_| "Stan pomiarów niedostępny.")?;
        state.opted_in = enabled;
        if !enabled {
            state.last = None;
        }
        Ok(())
    }

    fn read_system_ticks() -> Option<[u64; 8]> {
        let mut reader = BufReader::new(File::open("/proc/stat").ok()?.take(2048));
        let mut line = String::new();
        reader.read_line(&mut line).ok()?;
        let mut fields = line.split_whitespace();
        if fields.next()? != "cpu" {
            return None;
        }
        let mut ticks = [0; 8];
        for tick in &mut ticks {
            *tick = fields.next()?.parse().ok()?;
        }
        Some(ticks)
    }

    fn process_pss(env: &mut Env<'_>) -> Option<u64> {
        optional(env, |env| {
            let info = env.new_object(jni::jni_str!("android/os/Debug$MemoryInfo"), jni::jni_sig!("()V"), &[])?;
            env.call_static_method(jni::jni_str!("android/os/Debug"), jni::jni_str!("getMemoryInfo"), jni::jni_sig!("(Landroid/os/Debug$MemoryInfo;)V"),
                &[JValue::Object(&info)],
            )?;
            let kib = env.call_method(&info, jni::jni_str!("getTotalPss"), jni::jni_sig!("()I"), &[])?.i()?;
            Ok(u64::try_from(kib)
                .ok()
                .and_then(|value| value.checked_mul(1024)))
        })
        .flatten()
    }

    fn in_foreground(env: &mut Env<'_>) -> Option<bool> {
        optional(env, |env| {
            let process = env.new_object(jni::jni_str!("android/app/ActivityManager$RunningAppProcessInfo"), jni::jni_sig!("()V"),
                &[],
            )?;
            env.call_static_method(jni::jni_str!("android/app/ActivityManager"), jni::jni_str!("getMyMemoryState"), jni::jni_sig!("(Landroid/app/ActivityManager$RunningAppProcessInfo;)V"),
                &[JValue::Object(&process)],
            )?;
            Ok(env.get_field(&process, jni::jni_str!("importance"), jni::jni_sig!("I"))?.i()? == 100)
        })
    }

    pub(super) fn foreground_now() -> Result<bool, String> {
        with_android_context(|env, _| Ok(in_foreground(env) == Some(true)))
    }

    fn read_energy(env: &mut Env<'_>, context: &jni::objects::JObject<'_>) -> super::SafetyEnergy {
        let battery_percent = optional(env, |env| {
            let service = system_service(env, context, "batterymanager")?;
            if service.is_null() {
                return Ok(None);
            }
            let percent = env
                .call_method(service, jni::jni_str!("getIntProperty"), jni::jni_sig!("(I)I"), &[JValue::Int(4)])?
                .i()?;
            Ok(u8::try_from(percent)
                .ok()
                .filter(|candidate| *candidate <= 100))
        })
        .flatten();
        let charging = optional(env, |env| {
            let service = system_service(env, context, "batterymanager")?;
            if service.is_null() {
                return Ok(None);
            }
            env.call_method(service, jni::jni_str!("isCharging"), jni::jni_sig!("()Z"), &[])?
                .z()
                .map(Some)
        })
        .flatten();
        let thermal_status = optional(env, |env| {
            let service = system_service(env, context, "power")?;
            if service.is_null() {
                return Ok(None);
            }
            let code = env
                .call_method(service, jni::jni_str!("getCurrentThermalStatus"), jni::jni_sig!("()I"), &[])?
                .i()?;
            Ok(u8::try_from(code).ok().filter(|candidate| *candidate <= 6))
        })
        .flatten();
        super::SafetyEnergy { battery_percent, charging, thermal_status }
    }

    /// Current value, no forecast. Android returns NaN when asked more often
    /// than about every 10 s; the sample cache already spaces the reads by 15 s.
    /// Before Android 11 the method does not exist and the reading is absent.
    fn thermal_headroom(env: &mut Env<'_>, context: &jni::objects::JObject<'_>) -> Option<f64> {
        optional(env, |env| {
            let service = system_service(env, context, "power")?;
            if service.is_null() {
                return Ok(None);
            }
            let raw = env
                .call_method(service, jni::jni_str!("getThermalHeadroom"), jni::jni_sig!("(I)F"), &[JValue::Int(0)])?
                .f()?;
            Ok(super::thermal_headroom_value(raw))
        })
        .flatten()
    }

    /// The last battery broadcast, which Android keeps; a null receiver only
    /// reads it and registers nothing.
    fn battery_temperature(env: &mut Env<'_>, context: &jni::objects::JObject<'_>) -> Option<f64> {
        optional(env, |env| {
            let action = env.new_string("android.intent.action.BATTERY_CHANGED")?;
            let filter = env.new_object(jni::jni_str!("android/content/IntentFilter"), jni::jni_sig!("(Ljava/lang/String;)V"),
                &[JValue::Object(action.as_ref())],
            )?;
            let intent = env
                .call_method(context, jni::jni_str!("registerReceiver"),
                    jni::jni_sig!("(Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;)Landroid/content/Intent;"),
                    &[JValue::Object(&jni::objects::JObject::null()), JValue::Object(&filter)],
                )?
                .l()?;
            if intent.is_null() {
                return Ok(None);
            }
            let extra = env.new_string("temperature")?;
            let tenths = env
                .call_method(&intent, jni::jni_str!("getIntExtra"), jni::jni_sig!("(Ljava/lang/String;I)I"),
                    &[JValue::Object(extra.as_ref()), JValue::Int(i32::MIN)],
                )?
                .i()?;
            Ok(super::battery_celsius(tenths))
        })
        .flatten()
    }

    pub(super) fn system_memory() -> Result<super::SystemMemory, String> {
        // Explicit operation boundary only; no telemetry state is touched.
        with_android_context(|env, context| {
            let low_memory = optional(env, |env| {
                let manager = system_service(env, context, "activity")?;
                if manager.is_null() {
                    return Ok(None);
                }
                let info = env.new_object(jni::jni_str!("android/app/ActivityManager$MemoryInfo"), jni::jni_sig!("()V"), &[])?;
                env.call_method(&manager, jni::jni_str!("getMemoryInfo"), jni::jni_sig!("(Landroid/app/ActivityManager$MemoryInfo;)V"),
                    &[JValue::Object(&info)],
                )?;
                Ok(Some(env.get_field(&info, jni::jni_str!("lowMemory"), jni::jni_sig!("Z"))?.z()?))
            })
            .flatten();
            Ok(super::SystemMemory {
                available_bytes: memory_bytes(env, context, "availMem"),
                low_memory,
            })
        })
    }

    pub(super) fn safety_energy(background_work: bool) -> Result<super::SafetyEnergy, String> {
        // Explicit operation boundary only. No telemetry opt-in, cache or
        // periodic sampler state is changed by this read.
        if !super::may_read_energy(foreground_now()?, background_work,
            || crate::android_background::running() == Ok(true)) {
            return Err("Local resource operation requires foreground".into());
        }
        with_android_context(|env, context| Ok(read_energy(env, context)))
    }

    pub(super) fn sample(
        foreground: bool,
        active: Option<bool>,
    ) -> Result<Option<ResourceSnapshot>, String> {
        let mut state = STATE.lock().map_err(|_| "Stan pomiarów niedostępny.")?;
        if !state.opted_in || !foreground {
            state.last = None;
            return Ok(None);
        }
        let tick = Instant::now();
        let observed_at_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()
            .and_then(|elapsed| u64::try_from(elapsed.as_millis()).ok())
            .ok_or("Czas pomiaru niedostępny.")?;
        let cached = state
            .last
            .as_ref()
            .is_some_and(|last| sample_is_fresh(active.unwrap_or(false), observed_at_ms, last.value.observed_at_ms));
        let sample_id = if cached {
            String::new()
        } else {
            let mut entropy = [0u8; 16];
            getrandom::fill(&mut entropy).map_err(|_| "Identyfikator pomiaru niedostępny.")?;
            entropy
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect::<String>()
        };

        with_android_context(|env, context| {
            if in_foreground(env) != Some(true) {
                state.last = None;
                return Ok(None);
            }
            if cached {
                return Ok(state.last.as_ref().map(|last| last.value.clone()));
            }
            // A long pause, backward wall-clock jump or suspend discards the
            // previous CPU baseline instead of claiming fresh instantaneous CPU.
            if state.last.as_ref().is_some_and(|last| {
                let wall = observed_at_ms.checked_sub(last.value.observed_at_ms);
                let monotonic = tick.duration_since(last.started).as_millis();
                wall.is_none_or(|age| age > 120_000 || u128::from(age) > monotonic + 5_000)
            }) {
                state.last = None;
            }

            let ticks = read_system_ticks();
            let process_ms = optional(env, |env| {
                env.call_static_method(jni::jni_str!("android/os/Process"), jni::jni_str!("getElapsedCpuTime"), jni::jni_sig!("()J"), &[])?
                    .j()
            })
            .and_then(|value| u64::try_from(value).ok());
            let window_ms = state
                .last
                .as_ref()
                .and_then(|last| u64::try_from(tick.duration_since(last.started).as_millis()).ok());
            let system_cpu_busy_percent = state
                .last
                .as_ref()
                .and_then(|last| system_busy(last.previous_ticks?, ticks?));
            let process_cpu_percent_of_one_core = state.last.as_ref().and_then(|last| {
                let elapsed = window_ms.filter(|value| *value > 0)?;
                let delta = process_ms?.checked_sub(last.process_cpu_ms?)?;
                Some(100.0 * delta as f64 / elapsed as f64)
            });
            let app_storage_available_bytes = optional(env, |env| {
                let directory = env
                    .call_method(context, jni::jni_str!("getFilesDir"), jni::jni_sig!("()Ljava/io/File;"), &[])?
                    .l()?;
                if directory.is_null() {
                    return Ok(None);
                }
                let path = env
                    .call_method(&directory, jni::jni_str!("getAbsolutePath"), jni::jni_sig!("()Ljava/lang/String;"), &[])?
                    .l()?;
                let stat = env.new_object(jni::jni_str!("android/os/StatFs"), jni::jni_sig!("(Ljava/lang/String;)V"),
                    &[JValue::Object(&path)],
                )?;
                let bytes = env
                    .call_method(&stat, jni::jni_str!("getAvailableBytes"), jni::jni_sig!("()J"), &[])?
                    .j()?;
                Ok(u64::try_from(bytes).ok())
            })
            .flatten();
            let mut meminfo = String::new();
            if let Ok(file) = File::open("/proc/meminfo") {
                if file.take(8192).read_to_string(&mut meminfo).is_err() {
                    meminfo.clear();
                }
            }
            let super::SafetyEnergy { battery_percent, charging, thermal_status } = read_energy(env, context);
            let value = ResourceSnapshot {
                schema_version: 1,
                active,
                sample_id,
                observed_at_ms,
                sample_window_ms: window_ms,
                system_ram_available_bytes: memory_bytes(env, context, "availMem"),
                process_pss_bytes: process_pss(env),
                system_cpu_busy_percent,
                process_cpu_percent_of_one_core,
                app_storage_available_bytes,
                swap_total_bytes: swap_bytes(&meminfo, "SwapTotal:"),
                swap_free_bytes: swap_bytes(&meminfo, "SwapFree:"),
                battery_percent,
                charging,
                thermal_status,
                battery_temperature_c: battery_temperature(env, context),
                thermal_headroom: thermal_headroom(env, context),
            };
            state.last = Some(TimedSample {
                started: tick,
                previous_ticks: ticks,
                process_cpu_ms: process_ms,
                value: value.clone(),
            });
            Ok(Some(value))
        })
    }
}

pub(crate) fn set_enabled(enabled: bool) -> Result<(), String> {
    #[cfg(target_os = "android")]
    return platform::set_enabled(enabled);
    #[cfg(not(target_os = "android"))]
    {
        let _ = enabled;
        Err("Pomiary są dostępne tylko na Androidzie.".into())
    }
}

// Preserve native executor call sites; the one collector/cache owns all observations.
#[cfg(target_os = "android")]
pub(crate) fn sample(foreground: bool, active: bool) -> Result<Option<ResourceSnapshot>, String> {
    sample_with_activity(foreground, Some(active))
}

pub(crate) fn sample_with_activity(foreground: bool, active: Option<bool>) -> Result<Option<ResourceSnapshot>, String> {
    #[cfg(target_os = "android")]
    return platform::sample(foreground, active);
    #[cfg(not(target_os = "android"))]
    {
        let _ = (foreground, active);
        Err("Pomiary są dostępne tylko na Androidzie.".into())
    }
}

pub(crate) fn activity_now() -> Option<bool> {
    #[cfg(target_os = "android")]
    {
        if crate::android_local_llama::generation_active() { return Some(true); }
        crate::android_llama_runtime::observed_runtime_phase().ok().map(|phase| phase == "generating")
    }
    #[cfg(not(target_os = "android"))]
    None
}

#[cfg(target_os = "android")]
pub(crate) fn foreground_now() -> Result<bool, String> {
    platform::foreground_now()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_move_is_computed_with_the_screen_off_only_while_the_service_runs() {
        assert!(may_read_energy(true, false, || panic!("not asked on the screen")));
        assert!(may_read_energy(false, true, || true));
        assert!(!may_read_energy(false, true, || false));
        assert!(!may_read_energy(false, false, || true));
    }

    #[test]
    fn counter_reset_and_idle_are_not_confused() {
        assert_eq!(system_busy([0; 8], [0; 8]), None);
        assert_eq!(system_busy([10; 8], [1; 8]), None);
        assert_eq!(system_busy([0; 8], [0, 0, 0, 1, 1, 0, 0, 0]), Some(0.0));
        assert_eq!(system_busy([0; 8], [1, 0, 0, 1, 0, 0, 0, 0]), Some(50.0));
    }

    #[test]
    fn battery_temperature_converts_tenths_and_rejects_impossible_readings() {
        assert_eq!(battery_celsius(365), Some(36.5));
        assert_eq!(battery_celsius(0), Some(0.0));
        assert_eq!(battery_celsius(-40), Some(-4.0));
        assert_eq!(battery_celsius(1_200), Some(120.0));
        assert_eq!(battery_celsius(1_201), None);
        assert_eq!(battery_celsius(-401), None);
        // The value we pass as "missing extra".
        assert_eq!(battery_celsius(i32::MIN), None);
    }

    #[test]
    fn thermal_headroom_keeps_overheating_and_rejects_unsupported_readings() {
        assert_eq!(thermal_headroom_value(0.0), Some(0.0));
        assert_eq!(thermal_headroom_value(0.7), Some(0.7));
        assert_eq!(thermal_headroom_value(1.25), Some(1.25));
        assert_eq!(thermal_headroom_value(f32::NAN), None);
        assert_eq!(thermal_headroom_value(f32::INFINITY), None);
        assert_eq!(thermal_headroom_value(-0.1), None);
        assert_eq!(thermal_headroom_value(10.1), None);
    }

    #[test]
    fn cadence_differs_between_active_and_idle_and_rejects_future_samples() {
        assert!(sample_is_fresh(true, 14_999, 0));
        assert!(!sample_is_fresh(true, 15_000, 0));
        assert!(sample_is_fresh(false, 59_999, 0));
        assert!(!sample_is_fresh(false, 60_000, 0));
        assert!(!sample_is_fresh(false, 100, 101));
    }

    #[test]
    fn swap_parsing_preserves_valid_zero_and_rejects_unknown_units() {
        assert_eq!(
            swap_bytes("SwapTotal: 1024 kB\nSwapFree: 0 kB\n", "SwapFree:"),
            Some(0)
        );
        assert_eq!(
            swap_bytes("SwapTotal: 1024 kB\n", "SwapTotal:"),
            Some(1048576)
        );
        assert_eq!(swap_bytes("SwapTotal: 1024 MiB\n", "SwapTotal:"), None);
        assert_eq!(swap_bytes("", "SwapTotal:"), None);
    }
}
