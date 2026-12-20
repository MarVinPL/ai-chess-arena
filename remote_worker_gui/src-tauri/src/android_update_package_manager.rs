//! Android PackageManager evidence for a staged APK. Read-only; no install intent.
//! Java/Kotlin generated directories are intentionally not modified: Tauri
//! creates them per build, while JNI accesses the installed Android runtime.

use std::path::Path;
use jni::{objects::{JByteArray, JObject, JObjectArray, JValue}, Env};
use sha2::{Digest, Sha256};
use crate::android_update_identity::{
    check_platform_apk_identity, IdentityCheck, PlatformApkIdentity, WORKER_PACKAGE_ID,
};

const GET_SIGNING_CERTIFICATES: i32 = 0x08000000; // PackageManager API 28+

fn java_error(_: jni::errors::Error) -> String {
    "Android PackageManager nie udostępnił zweryfikowanych danych APK".into()
}

fn read_android_identity(
    env: &mut Env<'_>,
    package_info: &JObject<'_>,
) -> Result<PlatformApkIdentity, String> {
    if package_info.is_null() {
        return Err("Android nie znalazł informacji o pakiecie".into());
    }
    let name_obj = env.get_field(package_info, jni::jni_str!("packageName"), jni::jni_sig!("Ljava/lang/String;"))
        .map_err(java_error)?.l().map_err(java_error)?;
    if name_obj.is_null() {
        return Err("Brak nazwy pakietu".into());
    }
    let package_name = crate::jni_bridge::object_to_string(env, name_obj).map_err(java_error)?;
    let raw_version = env.call_method(package_info, jni::jni_str!("getLongVersionCode"), jni::jni_sig!("()J"), &[])
        .map_err(java_error)?.j().map_err(java_error)?;
    if raw_version <= 0 { return Err("Nieprawidłowy versionCode APK".into()); }

    let signing_info = env.get_field(package_info, jni::jni_str!("signingInfo"),
        jni::jni_sig!("Landroid/content/pm/SigningInfo;")).map_err(java_error)?
        .l().map_err(java_error)?;
    if signing_info.is_null() { return Err("Android nie odczytał podpisu APK".into()); }
    let multiple = env.call_method(&signing_info, jni::jni_str!("hasMultipleSigners"), jni::jni_sig!("()Z"), &[])
        .map_err(java_error)?.z().map_err(java_error)?;
    if multiple { return Err("APK podpisany wieloma certyfikatami".into()); }
    let signers = env.call_method(&signing_info, jni::jni_str!("getApkContentsSigners"),
        jni::jni_sig!("()[Landroid/content/pm/Signature;"), &[])
        .map_err(java_error)?.l().map_err(java_error)?;
    if signers.is_null() { return Err("Brak podpisujących APK".into()); }
    let array = unsafe { JObjectArray::<JObject>::from_raw(env, signers.into_raw()) };
    let count = array.len(env).map_err(java_error)?;
    if count != 1 { return Err("Niejednoznaczny podpis APK".into()); }
    let signer = array.get_element(env, 0).map_err(java_error)?;
    let bytes = env.call_method(&signer, jni::jni_str!("toByteArray"), jni::jni_sig!("()[B"), &[])
        .map_err(java_error)?.l().map_err(java_error)?;
    if bytes.is_null() { return Err("Brak certyfikatu APK".into()); }
    let der = {
        let bytes = unsafe { JByteArray::from_raw(env, bytes.into_raw()) };
        env.convert_byte_array(&bytes).map_err(java_error)?
    };
    if der.is_empty() || der.len() > 128 * 1024 {
        return Err("Nieprawidłowy certyfikat podpisującego".into());
    }
    let sha256 = crate::hexfmt::hex(Sha256::digest(der));
    Ok(PlatformApkIdentity {
        package_name,
        long_version_code: raw_version as u64,
        certificate_sha256: sha256,
        platform_signing_verified: true,
        current_signer_count: 1,
    })
}

/// Report whether Android currently allows *this installed app* to request
/// a user-confirmed package installation. This is only a diagnostic: the
/// package-install permission does NOT verify the APK, coordinator, or grant
/// silent installation. Errors (including unsupported APIs) fail closed.
pub(crate) fn can_request_package_installation() -> Result<bool, String> {
    crate::jni_bridge::with_context(|env, context| {
        let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
            jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
            .map_err(java_error)?.l().map_err(java_error)?;
        if pm.is_null() { return Err("Brak Android PackageManager".into()); }
        Ok(env.call_method(&pm, jni::jni_str!("canRequestPackageInstalls"), jni::jni_sig!("()Z"), &[])
            .map_err(java_error)?.z().map_err(java_error)?)
    }).map_err(|e| e.0)
}

/// Read the *installed* Worker's package identity after Android restarts us.
/// This is stronger than a displayed Cargo version: PackageManager supplies
/// the actual installed versionCode and signing certificate. No JS inputs.
#[allow(dead_code)]
pub(crate) fn inspect_installed_worker_identity() -> Result<PlatformApkIdentity, String> {
    crate::jni_bridge::with_context(|env, context| {
        let own_name = env.call_method(context, jni::jni_str!("getPackageName"),
            jni::jni_sig!("()Ljava/lang/String;"), &[])
            .map_err(java_error)?.l().map_err(java_error)?;
        if own_name.is_null() {
            return Err("Nie można potwierdzić pakietu uruchomionej aplikacji".into());
        }
        let actual_name = crate::jni_bridge::object_to_string(env, own_name).map_err(java_error)?;
        if actual_name != WORKER_PACKAGE_ID {
            return Err("Uruchomiony pakiet nie jest Workerem Areny".into());
        }
        let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
            jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
            .map_err(java_error)?.l().map_err(java_error)?;
        if pm.is_null() { return Err("Brak Android PackageManager".into()); }
        let package_name = env.new_string(WORKER_PACKAGE_ID).map_err(java_error)?;
        let info = env.call_method(&pm, jni::jni_str!("getPackageInfo"),
            jni::jni_sig!("(Ljava/lang/String;I)Landroid/content/pm/PackageInfo;"),
            &[JValue::Object(package_name.as_ref()), JValue::Int(GET_SIGNING_CERTIFICATES)])
            .map_err(java_error)?.l().map_err(java_error)?;
        let identity = read_android_identity(env, &info)?;
        if env.exception_check() {
            env.exception_clear();
            return Err("Nie można odczytać tożsamości APK".into());
        }
        Ok(identity)
    }).map_err(|e| e.0)
}

/// Obtain both identities via Android PackageManager. The native caller
/// supplies a private staged path. Missing signatures and downgrades fail closed.
/// Inspect both signed identities and versionCodes in one OS operation.
pub(crate) fn inspect_staged_worker_apk_details(
    archive: &Path,
) -> Result<(IdentityCheck, u64, u64), String> {
    if !archive.is_absolute() { return Err("Nieprawidłowa ścieżka APK".into()); }
    let archive_path = archive.to_str().ok_or("Nieprawidłowa nazwa APK")?;
    crate::jni_bridge::with_context(|env, context| {
    let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
        jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
        .map_err(java_error)?.l().map_err(java_error)?;
    if pm.is_null() { return Err("Brak Android PackageManager".into()); }

    let worker_name = env.new_string(WORKER_PACKAGE_ID).map_err(java_error)?;
    let installed = env.call_method(&pm, jni::jni_str!("getPackageInfo"),
        jni::jni_sig!("(Ljava/lang/String;I)Landroid/content/pm/PackageInfo;"),
        &[JValue::Object(worker_name.as_ref()), JValue::Int(GET_SIGNING_CERTIFICATES)])
        .map_err(java_error)?.l().map_err(java_error)?;
    let installed_identity = read_android_identity(env, &installed)?;

    let archive_name = env.new_string(archive_path).map_err(java_error)?;
    let candidate = env.call_method(&pm, jni::jni_str!("getPackageArchiveInfo"),
        jni::jni_sig!("(Ljava/lang/String;I)Landroid/content/pm/PackageInfo;"),
        &[JValue::Object(archive_name.as_ref()), JValue::Int(GET_SIGNING_CERTIFICATES)])
        .map_err(java_error)?.l().map_err(java_error)?;
    let candidate_identity = read_android_identity(env, &candidate)?;
    Ok((check_platform_apk_identity(&installed_identity, &candidate_identity),
        installed_identity.long_version_code, candidate_identity.long_version_code))
    }).map_err(|e| e.0)
}

/// PackageManager history is a hint, not proof of a clean credential store.
pub(crate) fn inspect_install_times() -> Result<(i64, i64), String> {
    crate::jni_bridge::with_context(|env, context| {
        let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
            jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
            .map_err(java_error)?.l().map_err(java_error)?;
        let name = env.new_string(WORKER_PACKAGE_ID).map_err(java_error)?;
        let info = env.call_method(&pm, jni::jni_str!("getPackageInfo"),
            jni::jni_sig!("(Ljava/lang/String;I)Landroid/content/pm/PackageInfo;"),
            &[JValue::Object(name.as_ref()), JValue::Int(0)])
            .map_err(java_error)?.l().map_err(java_error)?;
        if info.is_null() { return Err("Brak historii pakietu".into()); }
        let first = env.get_field(&info, jni::jni_str!("firstInstallTime"), jni::jni_sig!("J"))
            .map_err(java_error)?.j().map_err(java_error)?;
        let last = env.get_field(&info, jni::jni_str!("lastUpdateTime"), jni::jni_sig!("J"))
            .map_err(java_error)?.j().map_err(java_error)?;
        if env.exception_check() {
            env.exception_clear();
            return Err("Nie można odczytać historii pakietu".into());
        }
        Ok((first, last))
    }).map_err(|e| e.0)
}
