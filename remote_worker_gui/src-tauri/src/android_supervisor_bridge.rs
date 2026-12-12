//! Android-only IPC to the independently signed STOP supervisor APK.
//! The Worker never has the observer key or an endpoint for signing evidence.
use jni::{objects::{JClass, JObject, JValue}, JNIEnv, JavaVM};
use std::os::fd::AsRawFd;
use crate::android_supervisor_handoff::Handoff;
use crate::android_model_runtime_guard::ModelSession;

const ERROR: &str = "Niezaufany lub niedostępny nadzorca STOP";

fn certificate() -> Result<&'static str, String> {
    let pin = option_env!("ARENA_STOP_SUPERVISOR_CERT_SHA256").ok_or(ERROR)?;
    if !crate::android_model_cache::valid_digest(pin) { return Err(ERROR.into()); }
    Ok(pin)
}

fn with_bridge<T>(
    action: impl FnOnce(&mut JNIEnv<'_>, &JClass<'_>, &JObject<'_>) -> jni::errors::Result<T>,
) -> Result<T, String> {
    let ctx = ndk_context::android_context();
    let vm = unsafe { JavaVM::from_raw(ctx.vm().cast()) }.map_err(|_| ERROR)?;
    let mut env = vm.attach_current_thread().map_err(|_| ERROR)?;
    let result = (|| {
        let context = unsafe { JObject::from_raw(ctx.context().cast()) };
        let loader = env.call_method(&context, "getClassLoader", "()Ljava/lang/ClassLoader;", &[])?.l()?;
        let name = env.new_string("pl.marvin.aichessarena.worker.WorkerSupervisorBridge")?;
        let class = env.call_method(&loader, "loadClass", "(Ljava/lang/String;)Ljava/lang/Class;",
            &[JValue::Object(name.as_ref())])?.l()?;
        action(&mut env, &JClass::from(class), &context)
    })();
    if env.exception_check().map_err(|_| ERROR)? {
        env.exception_clear().map_err(|_| ERROR)?;
        return Err(ERROR.into());
    }
    result.map_err(|_| ERROR.into())
}

pub(crate) fn check_peer() -> Result<(), String> {
    let pin = certificate()?;
    let trusted = with_bridge(|env, class, context| {
        let pin = env.new_string(pin)?;
        env.call_static_method(class, "checkPeer",
            "(Landroid/content/Context;Ljava/lang/String;)Z",
            &[JValue::Object(context), JValue::Object(pin.as_ref())])?.z()
    })?;
    if trusted { Ok(()) } else { Err(ERROR.into()) }
}

pub(crate) fn transfer(handoff: &Handoff, model: &crate::android_model_source::ApprovedGguf,
                       session: &ModelSession) -> Result<(), String> {
    let pin = certificate()?;
    let size = i64::try_from(model.size_bytes).map_err(|_| ERROR)?;
    let accepted = with_bridge(|env, class, context| {
        let pin = env.new_string(pin)?;
        let origin = env.new_string(handoff.origin())?;
        let worker = env.new_string(handoff.worker_id())?;
        let job = env.new_string(handoff.job_id())?;
        let lease = env.new_string(handoff.lease_sha256())?;
        let model = env.new_string(&model.sha256)?;
        env.call_static_method(class, "transfer",
            "(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;JI)Z",
            &[JValue::Object(context), JValue::Object(pin.as_ref()), JValue::Object(origin.as_ref()),
              JValue::Object(worker.as_ref()), JValue::Object(job.as_ref()), JValue::Object(lease.as_ref()),
              JValue::Object(model.as_ref()), JValue::Long(size), JValue::Int(session.file.as_raw_fd())])?.z()
    })?;
    if accepted { Ok(()) } else { Err(ERROR.into()) }
}

pub(crate) fn recover(handoff: &Handoff) -> Result<bool, String> {
    let pin = certificate()?;
    with_bridge(|env, class, context| {
        let pin = env.new_string(pin)?;
        let origin = env.new_string(handoff.origin())?;
        let worker = env.new_string(handoff.worker_id())?;
        let job = env.new_string(handoff.job_id())?;
        let lease = env.new_string(handoff.lease_sha256())?;
        env.call_static_method(class, "recover",
            "(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Z",
            &[JValue::Object(context), JValue::Object(pin.as_ref()), JValue::Object(origin.as_ref()),
              JValue::Object(worker.as_ref()), JValue::Object(job.as_ref()), JValue::Object(lease.as_ref())])?.z()
    })
}

pub(crate) fn release(handoff: &Handoff) -> Result<(), String> {
    with_bridge(|env, class, _| {
        let lease = env.new_string(handoff.lease_sha256())?;
        env.call_static_method(class, "release", "(Ljava/lang/String;)V", &[JValue::Object(lease.as_ref())])?;
        Ok(())
    })
}
