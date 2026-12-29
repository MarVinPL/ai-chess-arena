//! Opens Android's "install unknown apps" screen for this app and the fallback
//! update page. Kept apart from the installer module, which must never start activities.
use crate::android_update_identity::WORKER_PACKAGE_ID;

/// #923: Android's own "install unknown apps" switch for this app. Some phones
/// (HyperOS) do not offer it anywhere obvious in the system settings.
pub(crate) fn open_install_permission() -> Result<(), String> {
    start_activity("android.settings.MANAGE_UNKNOWN_APP_SOURCES", &format!("package:{WORKER_PACKAGE_ID}"))
        .map_err(|_| "Nie udało się otworzyć ustawień Androida".to_owned())
}

/// #949: the page opens in the phone's browser, which can also save the APK.
pub(crate) fn open_update_page() -> Result<(), String> {
    open_in_browser(crate::UPDATE_PAGE)
}

/// Callers pass only addresses built by the app itself.
pub(crate) fn open_in_browser(address: &str) -> Result<(), String> {
    start_activity("android.intent.action.VIEW", address)
        .map_err(|_| "Nie udało się otworzyć przeglądarki".to_owned())
}

fn start_activity(action: &str, address: &str) -> Result<(), crate::jni_bridge::JniFail> {
    use jni::objects::JValue;
    crate::jni_bridge::with_context_checked("Android odmówił otwarcia ekranu", |env, context| {
        let action = env.new_string(action)?;
        let address = env.new_string(address)?;
        let uri = env.call_static_method(jni::jni_str!("android/net/Uri"), jni::jni_str!("parse"),
            jni::jni_sig!("(Ljava/lang/String;)Landroid/net/Uri;"), &[JValue::Object(address.as_ref())])
            ?.l()?;
        let intent = env.new_object(jni::jni_str!("android/content/Intent"),
            jni::jni_sig!("(Ljava/lang/String;Landroid/net/Uri;)V"),
            &[JValue::Object(action.as_ref()), JValue::Object(&uri)])?;
        // FLAG_ACTIVITY_NEW_TASK
        env.call_method(&intent, jni::jni_str!("addFlags"), jni::jni_sig!("(I)Landroid/content/Intent;"),
            &[JValue::Int(0x1000_0000)])?;
        env.call_method(context, jni::jni_str!("startActivity"), jni::jni_sig!("(Landroid/content/Intent;)V"),
            &[JValue::Object(&intent)])?;
        Ok(())
    })
}

