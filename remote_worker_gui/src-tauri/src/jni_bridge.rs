//! Android JNI attachment for jni 0.22 (closure-based). Keeps the per-call Polish error
//! messages used before: closures return `JniFail`, which any `&str`/jni error converts to.
#![cfg(target_os = "android")]
use jni::{errors::Error, objects::JObject, Env, JavaVM};

#[derive(Debug)]
pub(crate) struct JniFail(pub(crate) String);

impl From<Error> for JniFail {
    fn from(_: Error) -> Self { Self("Błąd mostu Android JNI".to_owned()) }
}
impl From<&str> for JniFail {
    fn from(message: &str) -> Self { Self(message.to_owned()) }
}
impl From<String> for JniFail {
    fn from(message: String) -> Self { Self(message) }
}
impl From<JniFail> for String {
    fn from(fail: JniFail) -> Self { fail.0 }
}

/// Attach the current thread and give the closure the Android application `Context`.
/// Any pending Java exception is cleared by jni and surfaces as `Err`.
pub(crate) fn with_context<T>(
    action: impl FnOnce(&mut Env<'_>, &JObject<'_>) -> Result<T, JniFail>,
) -> Result<T, JniFail> {
    let ctx = ndk_context::android_context();
    let vm = unsafe { JavaVM::from_raw(ctx.vm().cast()) };
    vm.attach_current_thread(|env| {
        let context = unsafe { JObject::from_raw(env, ctx.context().cast()) };
        action(env, &context)
    })
}

/// Convert a `java.lang.String` returned through a `JObject` to a Rust `String`.
pub(crate) fn object_to_string(env: &mut Env<'_>, object: JObject<'_>) -> Result<String, Error> {
    let string = unsafe { jni::objects::JString::from_raw(env, object.into_raw()) };
    string.try_to_string(env)
}

/// Like `with_context`, but a Java exception left pending after the action succeeded is
/// still a failure (previous behaviour of the explicit `exception_check` tails).
pub(crate) fn with_context_checked<T>(
    pending_exception_message: &'static str,
    action: impl FnOnce(&mut Env<'_>, &JObject<'_>) -> Result<T, JniFail>,
) -> Result<T, JniFail> {
    with_context(|env, context| {
        let value = action(env, context)?;
        if env.exception_check() {
            env.exception_clear();
            return Err(JniFail::from(pending_exception_message));
        }
        Ok(value)
    })
}
