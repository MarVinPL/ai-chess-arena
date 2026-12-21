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

fn with_class<T>(action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JClass<'_>) -> Result<T, JniFail>) -> Result<T, String> {
    with_context_checked("Android DownloadManager zgłosił błąd", |env, context| {
        let loader = env.call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])?.l()?;
        let name = env.new_string(CLASS)?;
        let class = env.call_method(&loader, jni::jni_str!("loadClass"), jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
            &[JValue::Object(name.as_ref())]).map_err(|_| "Brak mostu DownloadManager w tej wersji")?.l()?;
        if class.is_null() { return Err("Brak mostu DownloadManager w tej wersji".into()); }
        let class = unsafe { JClass::from_raw(env, class.into_raw()) };
        action(env, context, &class)
    }).map_err(|e| e.0)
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
