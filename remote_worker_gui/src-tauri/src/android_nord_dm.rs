//! Issue #841 experiment: JNI bridge to WorkerNordDownloads.kt, which hands the
//! Qwen4 pack to the Android system DownloadManager (keeps downloading in the
//! background). Rust still verifies every file's SHA-256 before use.
#![cfg(target_os = "android")]

use crate::android_nord_pack::SystemDownloads;
use crate::jni_bridge::{object_to_string, with_context_checked, JniFail};
use jni::objects::{JClass, JObject, JValue};
use jni::Env;
use std::path::PathBuf;

const CLASS: &str = "pl.marvin.aichessarena.worker.WorkerNordDownloads";

/// Run `action` with one of the app's own Kotlin classes, loaded by the app's class loader.
pub(crate) fn with_app_class<T>(name: &str, missing: &'static str, failed: &'static str,
    action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JClass<'_>) -> Result<T, JniFail>) -> Result<T, String> {
    with_context_checked(failed, |env, context| {
        let loader = env.call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])?.l()?;
        let name = env.new_string(name)?;
        let class = env.call_method(&loader, jni::jni_str!("loadClass"), jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
            &[JValue::Object(name.as_ref())]).map_err(|_| missing)?.l()?;
        if class.is_null() { return Err(missing.into()); }
        let class = unsafe { JClass::from_raw(env, class.into_raw()) };
        action(env, context, &class)
    }).map_err(|e| e.0)
}

fn with_class<T>(action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JClass<'_>) -> Result<T, JniFail>) -> Result<T, String> {
    with_app_class(CLASS, "Brak mostu DownloadManager w tej wersji", "Android DownloadManager zgłosił błąd", action)
}

/// `<external files dir>/nord-pack-r13`, created if missing.
pub(crate) fn pack_dir() -> Result<PathBuf, String> {
    with_class(|env, context, class| {
        let path = env.call_static_method(class, jni::jni_str!("packDir"),
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])
            .map_err(|_| "Brak pamięci zewnętrznej aplikacji")?.l()?;
        Ok(PathBuf::from(object_to_string(env, path)?))
    })
}

pub(crate) struct AndroidDownloads;

impl SystemDownloads for AndroidDownloads {
    fn enqueue(&self, url: &str, file_name: &str, title: &str) -> Result<i64, String> {
        with_class(|env, context, class| {
            let (u, n, t) = (env.new_string(url)?, env.new_string(file_name)?, env.new_string(title)?);
            Ok(env.call_static_method(class, jni::jni_str!("enqueue"),
                jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)J"),
                &[JValue::Object(context), JValue::Object(u.as_ref()), JValue::Object(n.as_ref()), JValue::Object(t.as_ref())])
                .map_err(|_| "System odrzucił pobieranie")?.j()?)
        })
    }

    fn query(&self, id: i64) -> Result<Option<(i32, u64)>, String> {
        let raw = with_class(|env, context, class| {
            let s = env.call_static_method(class, jni::jni_str!("query"),
                jni::jni_sig!("(Landroid/content/Context;J)Ljava/lang/String;"),
                &[JValue::Object(context), JValue::Long(id)]).map_err(|_| "Błąd odczytu pobierania")?.l()?;
            Ok(object_to_string(env, s)?)
        })?;
        if raw == "missing" { return Ok(None); }
        let mut it = raw.split(',');
        let status = it.next().and_then(|v| v.parse().ok()).ok_or("Błędny stan pobierania")?;
        let bytes = it.next().and_then(|v| v.parse::<i64>().ok()).unwrap_or(0).max(0) as u64;
        Ok(Some((status, bytes)))
    }

    fn reason(&self, id: i64) -> Option<i32> {
        let raw = with_class(|env, context, class| {
            let s = env.call_static_method(class, jni::jni_str!("query"),
                jni::jni_sig!("(Landroid/content/Context;J)Ljava/lang/String;"),
                &[JValue::Object(context), JValue::Long(id)]).map_err(|_| "Błąd odczytu pobierania")?.l()?;
            Ok(object_to_string(env, s)?)
        }).ok()?;
        raw.split(',').nth(3).and_then(|v| v.parse().ok())
    }

    fn remove(&self, id: i64) -> Result<(), String> {
        with_class(|env, context, class| {
            env.call_static_method(class, jni::jni_str!("remove"),
                jni::jni_sig!("(Landroid/content/Context;J)I"), &[JValue::Object(context), JValue::Long(id)])
                .map_err(|_| "Nie można usunąć pobierania")?;
            Ok(())
        })
    }
}

fn notify(title: &str, text: &str, permille: i32, ongoing: bool) {
    let _ = with_class(|env, context, class| {
        let (t, x) = (env.new_string(title)?, env.new_string(text)?);
        env.call_static_method(class, jni::jni_str!("notifyVerify"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;IZ)V"),
            &[JValue::Object(context), JValue::Object(t.as_ref()), JValue::Object(x.as_ref()), JValue::Int(permille), JValue::Bool(ongoing)])?;
        Ok(())
    });
}

/// Ask for the notification permission (Android 13+) and register the SHA-256 progress hook.
pub(crate) fn enable_verify_notifications() {
    let _ = crate::android_nord_pack::VERIFY_HOOK.set(verify_progress);
    let _ = with_class(|env, context, class| {
        env.call_static_method(class, jni::jni_str!("requestNotifications"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
        Ok(())
    });
}

fn verify_progress(name: &str, done: u64, size: u64, elapsed: std::time::Duration) {
    let permille = if size == 0 { 0 } else { (done.saturating_mul(1000) / size) as i32 };
    let mut text = format!("{name}: {:.1}%", permille as f64 / 10.0);
    let secs = elapsed.as_secs_f64();
    if secs >= 10.0 && done > 0 && done < size {
        let rate = done as f64 / secs;
        let left = ((size - done) as f64 / rate / 60.0).ceil() as u64;
        text.push_str(&format!(", {:.0} MB/s, ok. {} min", rate / 1e6, left.max(1)));
    }
    notify("Sprawdzam model Qwen4 (SHA-256)", &text, permille, true);
}

/// Final notification after the download/check loop ends.
pub(crate) fn verify_finished(result: &Result<(), String>) {
    // The progress notification disappears when the check ends; only an error stays visible.
    match result {
        Ok(()) => cancel_notification(),
        Err(e) if crate::android_nord_pack::interrupted(e) => cancel_notification(),
        Err(e) => notify("Model Qwen4: błąd", e, -1, false),
    }
}

fn cancel_notification() {
    let _ = with_class(|env, context, class| {
        env.call_static_method(class, jni::jni_str!("cancelVerify"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
        Ok(())
    });
}

/// Whether the SHA-256 progress notification can be shown at all.
pub(crate) fn notifications_enabled() -> Option<bool> {
    with_class(|env, context, class| {
        Ok(env.call_static_method(class, jni::jni_str!("notificationsEnabled"),
            jni::jni_sig!("(Landroid/content/Context;)Z"), &[JValue::Object(context)])?.z()?)
    }).ok()
}

/// Ask for the permission, or open the app's notification settings.
pub(crate) fn open_notification_settings() -> Result<(), String> {
    with_class(|env, context, class| {
        env.call_static_method(class, jni::jni_str!("openNotificationSettings"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])
            .map_err(|_| "Nie można otworzyć ustawień powiadomień")?;
        Ok(())
    })
}
