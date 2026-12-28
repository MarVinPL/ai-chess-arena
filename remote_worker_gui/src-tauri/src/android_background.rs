//! JNI bridge to WorkerBackground.kt, the "Działaj w tle" switch.
#![cfg(target_os = "android")]

use crate::android_nord_dm::with_app_class;
use jni::objects::JValue;

const CLASS: &str = "pl.marvin.aichessarena.worker.WorkerBackground";
const MISSING: &str = "Ta wersja nie działa w tle";
const FAILED: &str = "Android nie włączył pracy w tle";

/// `None` only reads the switch; returns whether it is on.
pub(crate) fn mode(enable: Option<bool>) -> Result<bool, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        Ok(match enable {
            Some(on) => env.call_static_method(class, jni::jni_str!("setEnabled"),
                jni::jni_sig!("(Landroid/content/Context;Z)Z"), &[JValue::Object(context), JValue::Bool(on)])
                .map_err(|_| FAILED)?.z()?,
            None => env.call_static_method(class, jni::jni_str!("isEnabled"),
                jni::jni_sig!("(Landroid/content/Context;)Z"), &[JValue::Object(context)])?.z()?,
        })
    })
}

/// Whether the service runs now; false once the app was swiped away.
pub(crate) fn running() -> Result<bool, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, _context, class| {
        Ok(env.call_static_method(class, jni::jni_str!("isRunning"), jni::jni_sig!("()Z"), &[])?.z()?)
    })
}

/// Text of the running service's notification; returns whether the service runs.
pub(crate) fn show_status(title: &str, text: &str) -> Result<bool, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let (title, text) = (env.new_string(title)?, env.new_string(text)?);
        Ok(env.call_static_method(class, jni::jni_str!("showStatus"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;)Z"),
            &[JValue::Object(context), JValue::Object(title.as_ref()), JValue::Object(text.as_ref())])
            .map_err(|_| FAILED)?.z()?)
    })
}

/// Returns whether the switch was on.
pub(crate) fn suspend_for_update() -> Result<bool, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        Ok(env.call_static_method(class, jni::jni_str!("suspendForUpdate"),
            jni::jni_sig!("(Landroid/content/Context;)Z"), &[JValue::Object(context)])
            .map_err(|_| FAILED)?.z()?)
    })
}

/// Returns whether Android already leaves the app alone in Doze; `ask` opens its question if not.
pub(crate) fn battery_unrestricted(ask: bool) -> Result<bool, String> {
    with_app_class(CLASS, MISSING, "Nie udało się otworzyć ustawień baterii", |env, context, class| {
        Ok(env.call_static_method(class, jni::jni_str!("batteryUnrestricted"),
            jni::jni_sig!("(Landroid/content/Context;Z)Z"), &[JValue::Object(context), JValue::Bool(ask)])?.z()?)
    })
}

pub(crate) fn open_autostart() -> Result<(), String> {
    with_app_class(CLASS, MISSING, "Nie udało się otworzyć ustawień", |env, context, class| {
        env.call_static_method(class, jni::jni_str!("openAutostart"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
        Ok(())
    })
}
