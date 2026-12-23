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

/// Returns whether the switch was on.
pub(crate) fn suspend_for_update() -> Result<bool, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        Ok(env.call_static_method(class, jni::jni_str!("suspendForUpdate"),
            jni::jni_sig!("(Landroid/content/Context;)Z"), &[JValue::Object(context)])
            .map_err(|_| FAILED)?.z()?)
    })
}

pub(crate) fn open_autostart() -> Result<(), String> {
    with_app_class(CLASS, MISSING, "Nie udało się otworzyć ustawień", |env, context, class| {
        env.call_static_method(class, jni::jni_str!("openAutostart"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
        Ok(())
    })
}
