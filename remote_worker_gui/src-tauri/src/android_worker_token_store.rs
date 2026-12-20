//! Machine-token persistence using AndroidKeyStore + AES/GCM protected
//! SharedPreferences. No mock store or unencrypted file fallback.
use jni::{
    objects::{JClass, JObject, JValue},
    Env,
};
use crate::jni_bridge::JniFail;

use crate::credential_diagnostic::Observation;

pub(crate) struct AndroidTokenEntry;

fn java_failure(_: jni::errors::Error) -> String {
    // Do not forward Java exception messages because they might contain
    // credential metadata. Errors are intentionally generic and fail closed.
    "Android Keystore jest niedostępny albo token jest uszkodzony".to_owned()
}

const VAULT_FAILURE: &str = "Android Keystore jest niedostępny albo token jest uszkodzony";

fn with_vault<T>(
    operation: impl FnOnce(&mut Env<'_>, &JClass<'_>, &JObject<'_>) -> Result<T, String>,
) -> Result<T, String> {
    crate::jni_bridge::with_context(|env, context| {
        let loader = env
            .call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])
            .map_err(java_failure)?
            .l()
            .map_err(java_failure)?;
        let name = env
            .new_string("pl.marvin.aichessarena.worker.WorkerCredentialVault")
            .map_err(java_failure)?;
        // Attached Rust threads may not have the application class loader; resolve
        // the bundled Kotlin helper through the Android Context explicitly.
        let clazz = env
            .call_method(
                &loader,
                jni::jni_str!("loadClass"),
                jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
                &[JValue::Object(name.as_ref())],
            )
            .map_err(java_failure)?
            .l()
            .map_err(java_failure)?;
        if clazz.is_null() {
            return Err(JniFail::from("Brak natywnego magazynu tokenu Android"));
        }
        // jni clears a Java exception left pending when this closure ends and the
        // operation's own error is kept; any exception-driven Err is generic.
        let class = unsafe { JClass::from_raw(env, clazz.into_raw()) };
        operation(env, &class, context).map_err(JniFail::from)
    })
    .map_err(|failure| {
        if failure.0 == "Błąd mostu Android JNI" { VAULT_FAILURE.to_owned() } else { failure.0 }
    })
}

fn read_token(
    env: &mut Env<'_>, class: &JClass<'_>, context: &JObject<'_>,
) -> Result<Option<String>, String> {
    let result = env
        .call_static_method(
            class,
            jni::jni_str!("load"),
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"),
            &[JValue::Object(context)],
        )
        .map_err(java_failure)?
        .l()
        .map_err(java_failure)?;
    if result.is_null() {
        return Ok(None);
    }
    let record = crate::jni_bridge::object_to_string(env, result).map_err(java_failure)?;
    Ok(Some(record))
}

fn classify_failed_token_read(env: &mut Env<'_>, class: &JClass<'_>) -> Observation {
    // All operations in read_token are JNI calls. With no pending Java
    // exception, a failed call/conversion is a bridge error, not a key absence.
    if !env.exception_check() {
        return Observation::JniError;
    }
    let Some(failure) = env.exception_occurred() else { return Observation::Unknown; };
    env.exception_clear();
    let code = env.call_static_method(
        class, jni::jni_str!("diagnosticReadFailure"), jni::jni_sig!("(Ljava/lang/Throwable;)I"),
        &[JValue::Object(failure.as_ref())],
    ).and_then(|value| value.i());
    // Release the extra local reference; outer with_vault clears any new
    // pending exception. A classification failure never changes the denial.
    let _ = env.delete_local_ref(failure);
    match code {
        Ok(code) => Observation::from_kotlin_failure(code),
        Err(_) => Observation::Unknown,
    }
}

impl AndroidTokenEntry {
    pub(crate) fn read_optional(&self) -> Result<Option<String>, String> {
        with_vault(|env, class, context| read_token(env, class, context))
    }

    // Only the existing worker_token_state uses this variant. STOP and every
    // other consumer retain the ordinary read path and original error mapping.
    pub(crate) fn read_optional_observed(&self) -> (Result<Option<String>, String>, Observation) {
        let mut observation = Observation::Unknown;
        let result = with_vault(|env, class, context| {
            let result = read_token(env, class, context);
            if result.is_err() {
                observation = classify_failed_token_read(env, class);
            }
            result
        });
        (result, observation)
    }

    pub(crate) fn set_password(&self, token: &str) -> Result<(), String> {
        with_vault(|env, class, context| {
            let value = env.new_string(token).map_err(java_failure)?;
            env.call_static_method(
                class,
                jni::jni_str!("save"),
                jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)V"),
                &[JValue::Object(context), JValue::Object(value.as_ref())],
            )
            .map_err(java_failure)?;
            Ok(())
        })
    }

    pub(crate) fn delete_credential(&self) -> Result<(), String> {
        with_vault(|env, class, context| {
            env.call_static_method(
                class,
                jni::jni_str!("clear"),
                jni::jni_sig!("(Landroid/content/Context;)V"),
                &[JValue::Object(context)],
            )
            .map_err(java_failure)?;
            Ok(())
        })
    }
}

pub(crate) fn journal_root() -> Result<std::path::PathBuf, String> {
    with_vault(|env, class, context| {
        let value = env
            .call_static_method(
                class,
                jni::jni_str!("journalRoot"),
                jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"),
                &[JValue::Object(context)],
            )
            .map_err(java_failure)?
            .l()
            .map_err(java_failure)?;
        let path = crate::jni_bridge::object_to_string(env, value).map_err(java_failure)?;
        Ok(std::path::PathBuf::from(path))
    })
}

pub(crate) fn journal_read(slot: &str) -> Result<Option<String>, String> {
    with_vault(|env, class, context| {
        let name = env.new_string(slot).map_err(java_failure)?;
        let value = env
            .call_static_method(
                class,
                jni::jni_str!("journalLoad"),
                jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)Ljava/lang/String;"),
                &[JValue::Object(context), JValue::Object(name.as_ref())],
            )
            .map_err(java_failure)?
            .l()
            .map_err(java_failure)?;
        if value.is_null() {
            return Ok(None);
        }
        let raw = crate::jni_bridge::object_to_string(env, value).map_err(java_failure)?;
        Ok(Some(raw))
    })
}

pub(crate) fn journal_mutate(method: &str, slot: &str, raw: &str) -> Result<(), String> {
    if slot == "native-stop-v1" || !matches!(method, "journalInsert" | "journalDelete") {
        return Err("Niedozwolona operacja dziennika".into());
    }
    journal_mutate_inner(method, slot, raw)
}
pub(crate) fn stop_insert(proof: &crate::android_native_stop_outbox::ReportableStop) -> Result<(), String> {
    let bytes = proof.encoded();
    let raw = std::str::from_utf8(&bytes).map_err(|_| "Nieprawidłowy raport STOP")?;
    journal_mutate_inner("journalInsert", "native-stop-v1", raw)
}
pub(crate) fn stop_delete(
    receipt: &crate::android_native_stop_outbox::VerifiedStopReceipt, raw: &str,
) -> Result<(), String> {
    let binding = receipt.deletion_binding(raw).map_err(|_| "Niezgodny receipt STOP")?;
    with_vault(|env, class, context| {
        let expected = env.new_string(raw).map_err(java_failure)?;
        let proof = env.new_string(binding).map_err(java_failure)?;
        env.call_static_method(
            class,
            jni::jni_str!("journalDeleteNativeStop"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;)V"),
            &[JValue::Object(context), JValue::Object(expected.as_ref()), JValue::Object(proof.as_ref())],
        ).map_err(java_failure)?;
        Ok(())
    })
}

fn journal_mutate_inner(method: &str, slot: &str, raw: &str) -> Result<(), String> {
    let method_name = match method {
        "journalInsert" => jni::jni_str!("journalInsert"),
        "journalDelete" => jni::jni_str!("journalDelete"),
        _ => return Err("Niedozwolona operacja dziennika".into()),
    };
    with_vault(|env, class, context| {
        let name = env.new_string(slot).map_err(java_failure)?;
        let value = env.new_string(raw).map_err(java_failure)?;
        env.call_static_method(
            class,
            method_name,
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;)V"),
            &[
                JValue::Object(context),
                JValue::Object(name.as_ref()),
                JValue::Object(value.as_ref()),
            ],
        )
        .map_err(java_failure)?;
        Ok(())
    })
}
