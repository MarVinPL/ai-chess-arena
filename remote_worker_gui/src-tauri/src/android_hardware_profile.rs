//! Local Android hardware discovery. No device identifier, storage or transport.

use serde::Serialize;

#[derive(Serialize)]
pub(crate) struct HardwareProfile {
    schema_version: u32,
    declared: DeclaredHardware,
    detected: DetectedHardware,
}

#[derive(Default, Serialize)]
struct DeclaredHardware {
    manufacturer: Option<String>,
    model: Option<String>,
    soc_manufacturer: Option<String>,
    soc_model: Option<String>,
    android_release: Option<String>,
    android_api: Option<u32>,
    supported_abis: Option<Vec<String>>,
    vulkan_advertised: Option<bool>,
}

#[derive(Default, Serialize)]
struct DetectedHardware {
    process_logical_processors: Option<usize>,
    cpu_features: Option<Vec<&'static str>>,
    kernel_memory_total_bytes: Option<u64>,
    gpu_model: Option<String>,
}

#[cfg(any(target_os = "android", test))]
fn reported_string(value: String) -> Option<String> {
    let value = value.trim();
    if value.is_empty()
        || value.eq_ignore_ascii_case("unknown")
        || value.chars().any(char::is_control)
        || value.len() > 96
    {
        return None;
    }
    Some(value.to_owned())
}

#[cfg(target_os = "android")]
pub(crate) mod platform {
    use super::*;
    use jni::{
        errors::Result as JniResult,
        objects::{JObject, JObjectArray, JValue},
        strings::JNIString,
        Env,
    };

    const BUILD: &str = "android/os/Build";
    const VERSION: &str = "android/os/Build$VERSION";

    pub(crate) fn optional<T>(
        env: &mut Env<'_>,
        read: impl FnOnce(&mut Env<'_>) -> JniResult<T>,
    ) -> Option<T> {
        let result = read(env);
        if env.exception_check() {
            env.exception_clear();
            None
        } else {
            result.ok()
        }
    }

    fn build_string(env: &mut Env<'_>, class: &str, field: &str) -> Option<String> {
        optional(env, |env| {
            let object = env
                .get_static_field(&JNIString::new(class), &JNIString::new(field), jni::jni_sig!("Ljava/lang/String;"))?
                .l()?;
            if object.is_null() {
                return Ok(None);
            }
            let value = crate::jni_bridge::object_to_string(env, object)?;
            Ok(reported_string(value))
        })
        .flatten()
    }

    fn supported_abis(env: &mut Env<'_>) -> Option<Vec<String>> {
        optional(env, |env| {
            let raw = env
                .get_static_field(&JNIString::new(BUILD), jni::jni_str!("SUPPORTED_ABIS"), jni::jni_sig!("[Ljava/lang/String;"))?
                .l()?;
            if raw.is_null() {
                return Ok(None);
            }
            let array = unsafe { JObjectArray::<JObject>::from_raw(env, raw.into_raw()) };
            let length = array.len(env)? as i32;
            if !(1..=16).contains(&length) {
                return Ok(None);
            }
            let mut abis = Vec::with_capacity(length as usize);
            for index in 0..length {
                let item = array.get_element(env, index as usize)?;
                if item.is_null() {
                    return Ok(None);
                }
                let value = crate::jni_bridge::object_to_string(env, item)?;
                let Some(abi) = reported_string(value) else {
                    return Ok(None);
                };
                abis.push(abi);
            }
            Ok(Some(abis))
        })
        .flatten()
    }

    fn vulkan_advertised(env: &mut Env<'_>, context: &JObject<'_>) -> Option<bool> {
        optional(env, |env| {
            let manager = env
                .call_method(
                    context,
                    jni::jni_str!("getPackageManager"),
                    jni::jni_sig!("()Landroid/content/pm/PackageManager;"),
                    &[],
                )?
                .l()?;
            if manager.is_null() {
                return Ok(None);
            }
            let feature = env.new_string("android.hardware.vulkan.version")?;
            env.call_method(
                &manager,
                jni::jni_str!("hasSystemFeature"),
                jni::jni_sig!("(Ljava/lang/String;)Z"),
                &[JValue::Object(feature.as_ref())],
            )?
            .z()
            .map(Some)
        })
        .flatten()
    }

    pub(crate) fn system_service<'local>(
        env: &mut Env<'local>,
        context: &JObject<'_>,
        name: &str,
    ) -> JniResult<JObject<'local>> {
        let name = env.new_string(name)?;
        env.call_method(
            context,
            jni::jni_str!("getSystemService"),
            jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Object;"),
            &[JValue::Object(name.as_ref())],
        )?
        .l()
    }

    pub(crate) fn memory_bytes(
        env: &mut Env<'_>,
        context: &JObject<'_>,
        field: &str,
    ) -> Option<u64> {
        optional(env, |env| {
            let manager = system_service(env, context, "activity")?;
            if manager.is_null() {
                return Ok(None);
            }
            let info = env.new_object(jni::jni_str!("android/app/ActivityManager$MemoryInfo"), jni::jni_sig!("()V"), &[])?;
            env.call_method(
                &manager,
                jni::jni_str!("getMemoryInfo"),
                jni::jni_sig!("(Landroid/app/ActivityManager$MemoryInfo;)V"),
                &[JValue::Object(&info)],
            )?;
            let bytes = env.get_field(&info, &JNIString::new(field), jni::jni_sig!("J"))?.j()?;
            Ok(u64::try_from(bytes).ok())
        })
        .flatten()
    }

    #[cfg(target_arch = "aarch64")]
    fn cpu_features() -> Vec<&'static str> {
        use std::arch::is_aarch64_feature_detected;
        [
            ("neon", is_aarch64_feature_detected!("neon")),
            ("dotprod", is_aarch64_feature_detected!("dotprod")),
            ("i8mm", is_aarch64_feature_detected!("i8mm")),
        ]
        .into_iter()
        .filter_map(|(name, available)| available.then_some(name))
        .collect()
    }

    pub(crate) fn with_android_context<T>(
        operation: impl FnOnce(&mut Env<'_>, &JObject<'_>) -> JniResult<T>,
    ) -> Result<T, String> {
        crate::jni_bridge::with_context(|env, context| {
            Ok(env.with_local_frame(80, |env| operation(env, context))?)
        })
        .map_err(|_| "Nie można odczytać danych Androida.".into())
    }

    pub(super) fn inspect() -> Result<HardwareProfile, String> {
        with_android_context(|env, context| {
            let android_api = optional(env, |env| {
                env.get_static_field(&JNIString::new(VERSION), jni::jni_str!("SDK_INT"), jni::jni_sig!("I"))?.i()
            })
            .and_then(|value| u32::try_from(value).ok())
            .filter(|value| *value != 0);
            let (soc_manufacturer, soc_model) = if android_api.is_some_and(|api| api >= 31) {
                (
                    build_string(env, BUILD, "SOC_MANUFACTURER"),
                    build_string(env, BUILD, "SOC_MODEL"),
                )
            } else {
                (None, None)
            };
            let vulkan_advertised = if android_api.is_some_and(|api| api >= 24) {
                vulkan_advertised(env, context)
            } else {
                None
            };
            Ok(HardwareProfile {
                schema_version: 1,
                declared: DeclaredHardware {
                    manufacturer: build_string(env, BUILD, "MANUFACTURER"),
                    model: build_string(env, BUILD, "MODEL"),
                    soc_manufacturer,
                    soc_model,
                    android_release: build_string(env, VERSION, "RELEASE"),
                    android_api,
                    supported_abis: supported_abis(env),
                    vulkan_advertised,
                },
                detected: DetectedHardware {
                    process_logical_processors: std::thread::available_parallelism()
                        .ok()
                        .map(|value| value.get()),
                    #[cfg(target_arch = "aarch64")]
                    cpu_features: Some(cpu_features()),
                    #[cfg(not(target_arch = "aarch64"))]
                    cpu_features: None,
                    kernel_memory_total_bytes: memory_bytes(env, context, "totalMem")
                        .filter(|bytes| *bytes > 0),
                    gpu_model: None,
                },
            })
        })
    }
}

pub(crate) fn inspect() -> Result<HardwareProfile, String> {
    #[cfg(target_os = "android")]
    return platform::inspect();
    #[cfg(not(target_os = "android"))]
    Err("Profil sprzętowy jest dostępny tylko na Androidzie.".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_declared_values_reject_unknown_and_c0_controls() {
        assert_eq!(
            reported_string("  Test Phone  ".into()).as_deref(),
            Some("Test Phone")
        );
        for invalid in ["", " UNKNOWN ", "two\nlines", &"x".repeat(97)] {
            assert_eq!(reported_string(invalid.into()), None);
        }
    }

    #[test]
    fn contract_serializes_unknowns_in_separate_sourced_sections() {
        let value = serde_json::to_value(HardwareProfile {
            schema_version: 1,
            declared: DeclaredHardware::default(),
            detected: DetectedHardware::default(),
        })
        .unwrap();
        assert_eq!(value["schema_version"], 1);
        assert!(value["declared"]["soc_model"].is_null());
        assert!(value["declared"]["vulkan_advertised"].is_null());
        assert!(value["detected"]["kernel_memory_total_bytes"].is_null());
        assert!(value["detected"]["gpu_model"].is_null());
    }
}
