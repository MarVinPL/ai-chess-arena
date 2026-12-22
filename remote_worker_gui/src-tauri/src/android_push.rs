//! #934: JNI bridge to WorkerPush.kt. Obtains this installation's Firebase
//! token so the Arena can show a notification when a panel command waits.
#![cfg(target_os = "android")]

use crate::android_nord_dm::with_app_class;
use crate::jni_bridge::object_to_string;
use jni::objects::JValue;

const CLASS: &str = "pl.marvin.aichessarena.worker.WorkerPush";
const MISSING: &str = "Brak obsługi powiadomień w tej wersji";
const FAILED: &str = "Nie udało się włączyć powiadomień";

pub(crate) fn package_name() -> Result<String, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let name = env.call_static_method(class, jni::jni_str!("packageName"),
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])?.l()?;
        Ok(object_to_string(env, name)?)
    })
}

pub(crate) fn request_notifications() -> Result<(), String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        env.call_static_method(class, jni::jni_str!("requestNotifications"),
            jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
        Ok(())
    })
}

/// Blocks for up to 30 s; never call on the main thread.
pub(crate) fn token(config: &[String; 4]) -> Result<String, String> {
    with_app_class(CLASS, MISSING, FAILED, |env, context, class| {
        let (project, app, key, sender) = (env.new_string(&config[0])?, env.new_string(&config[1])?,
            env.new_string(&config[2])?, env.new_string(&config[3])?);
        let token = env.call_static_method(class, jni::jni_str!("token"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;"),
            &[JValue::Object(context), JValue::Object(project.as_ref()), JValue::Object(app.as_ref()),
              JValue::Object(key.as_ref()), JValue::Object(sender.as_ref())])
            .map_err(|_| FAILED)?.l()?;
        let token = object_to_string(env, token)?;
        Ok(token.strip_prefix('!').map_or_else(|| Ok(token.clone()), |why| Err(format!("{FAILED}: {why}"))))
    })?
}
