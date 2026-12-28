//! Issue #487: JNI bridge to WorkerAlerts.kt, the Android notifications.
#![cfg(target_os = "android")]

use crate::android_nord_dm::with_app_class;
use crate::jni_bridge::object_to_string;
use crate::worker_notifications::Category;
use jni::objects::JValue;

const CLASS: &str = "pl.marvin.aichessarena.worker.WorkerAlerts";
const MISSING: &str = "Ta wersja nie ma powiadomień Androida";
const FAILED: &str = "Android nie zmienił ustawień powiadomień";

fn key(category: Category) -> Result<&'static str, String> {
    match category {
        Category::Connection => Ok("connection"),
        Category::Jobs => Ok("jobs"),
        Category::Updates => Ok("updates"),
        Category::Models => Err("Ta kategoria nie ma powiadomień Androida".into()),
    }
}

/// Whether Android lets the app notify, the three switches, and once after a
/// tap on the unfinished update: `open_updates`.
pub(crate) fn state() -> Result<serde_json::Value, String> {
    let raw = with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let text = env.call_static_method(class, jni::jni_str!("state"),
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])?.l()?;
        Ok(object_to_string(env, text)?)
    })?;
    let [allowed, connection, jobs, updates, open_updates] = raw.split(',').map(|v| v == "1").collect::<Vec<_>>()
        .try_into().map_err(|_| FAILED)?;
    Ok(serde_json::json!({"state": "ok", "allowed": allowed, "open_updates": open_updates,
        "on": {"connection": connection, "jobs": jobs, "updates": updates}}))
}

pub(crate) fn set(category: Category, on: bool) -> Result<(), String> {
    let key = key(category)?;
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let key = env.new_string(key)?;
        env.call_static_method(class, jni::jni_str!("setEnabled"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Z)V"),
            &[JValue::Object(context), JValue::Object(key.as_ref()), JValue::Bool(on)]).map_err(|_| FAILED)?;
        Ok(())
    })
}

/// Returns false when the app is on screen, the switch is off or Android refuses.
pub(crate) fn show(category: Category) -> Result<bool, String> {
    let key = key(category)?;
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let key = env.new_string(key)?;
        Ok(env.call_static_method(class, jni::jni_str!("show"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)Z"),
            &[JValue::Object(context), JValue::Object(key.as_ref())]).map_err(|_| FAILED)?.z()?)
    })
}

pub(crate) fn clear(category: Category) -> Result<(), String> {
    let key = key(category)?;
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let key = env.new_string(key)?;
        env.call_static_method(class, jni::jni_str!("clear"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)V"),
            &[JValue::Object(context), JValue::Object(key.as_ref())]).map_err(|_| FAILED)?;
        Ok(())
    })
}

pub(crate) fn open_settings() -> Result<(), String> {
    with_app_class(CLASS, MISSING, "Nie udało się otworzyć ustawień", |env, context, class| {
        env.call_static_method(class, jni::jni_str!("openSettings"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
        Ok(())
    })
}
