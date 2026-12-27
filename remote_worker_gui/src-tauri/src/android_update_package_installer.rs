//! Android PackageInstaller session inventory and uncommitted APK staging.
//! No Session.commit(), intent or package installation.
//! Sessions can disappear after completion; absence is NEVER success or
//! evidence that the coordinator hold may be cleared.

use jni::{objects::JObject, Env};
use crate::android_update_identity::WORKER_PACKAGE_ID;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SessionObservation {
    NoVisibleSession,
    Uncommitted,
    CommittedOrAwaitingConsent,
    Ambiguous,
}

fn jni_error(_: jni::errors::Error) -> String {
    "Nie można odczytać własnych sesji instalatora Android".into()
}

fn java_string(env: &mut Env<'_>, object: JObject<'_>) -> Result<Option<String>, String> {
    if object.is_null() { return Ok(None); }
    Ok(Some(crate::jni_bridge::object_to_string(env, object).map_err(jni_error)?))
}

/// Classify only sessions belonging to this installed app and naming Worker
/// as target; unexpected owners/targets fail closed as Ambiguous.
pub(crate) fn observe_own_session() -> Result<SessionObservation, String> {
    observe_own_session_details().map(|(observation, _)| observation)
}

pub(crate) fn observe_own_session_details() -> Result<(SessionObservation, Option<i32>), String> {
    observe_own_session_details_for_referrer(None)
}

/// The referrer identifies a non-secret local operation, not authority to
/// install. A missing or rewritten value is ambiguous.
pub(crate) fn observe_own_session_details_for_referrer(expected: Option<&str>)
    -> Result<(SessionObservation, Option<i32>), String> {
    crate::jni_bridge::with_context_checked("Nie można odczytać sesji instalatora", |env, context| {
        let package = env.call_method(context, jni::jni_str!("getPackageName"), jni::jni_sig!("()Ljava/lang/String;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        let own_package = java_string(env, package)?
            .ok_or("Android nie udostępnił nazwy własnej aplikacji")?;
        if own_package != WORKER_PACKAGE_ID {
            return Err("Uruchomiono inną aplikację niż Worker".into());
        }

        let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
            jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        if pm.is_null() { return Err("Brak Android PackageManager".into()); }
        let installer = env.call_method(&pm, jni::jni_str!("getPackageInstaller"),
            jni::jni_sig!("()Landroid/content/pm/PackageInstaller;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        if installer.is_null() { return Err("Brak Android PackageInstaller".into()); }
        let sessions = env.call_method(&installer, jni::jni_str!("getMySessions"),
            jni::jni_sig!("()Ljava/util/List;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        if sessions.is_null() { return Err("Brak listy własnych sesji Android".into()); }
        let count = env.call_method(&sessions, jni::jni_str!("size"), jni::jni_sig!("()I"), &[])
            .map_err(jni_error)?.i().map_err(jni_error)?;
        if count < 0 || count > 1 {
            // Do not choose an arbitrary session if another install is ongoing.
            return Ok((SessionObservation::Ambiguous, None));
        }
        if count == 0 { return Ok((SessionObservation::NoVisibleSession, None)); }

        let info = env.call_method(&sessions, jni::jni_str!("get"), jni::jni_sig!("(I)Ljava/lang/Object;"),
            &[jni::objects::JValue::Int(0)])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        if info.is_null() { return Err("Nieprawidłowa sesja instalatora".into()); }
        let package = env.call_method(&info, jni::jni_str!("getAppPackageName"),
            jni::jni_sig!("()Ljava/lang/String;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        let target = java_string(env, package)?;
        let installer_name = env.call_method(&info, jni::jni_str!("getInstallerPackageName"),
            jni::jni_sig!("()Ljava/lang/String;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        let owner = java_string(env, installer_name)?;
        if target.as_deref() != Some(WORKER_PACKAGE_ID)
            || owner.as_deref() != Some(WORKER_PACKAGE_ID) {
            return Ok((SessionObservation::Ambiguous, None));
        }
        if let Some(expected) = expected {
            let uri = env.call_method(&info, jni::jni_str!("getReferrerUri"), jni::jni_sig!("()Landroid/net/Uri;"), &[])
                .map_err(jni_error)?.l().map_err(jni_error)?;
            if uri.is_null() { return Ok((SessionObservation::Ambiguous, None)); }
            let value = env.call_method(&uri, jni::jni_str!("toString"), jni::jni_sig!("()Ljava/lang/String;"), &[])
                .map_err(jni_error)?.l().map_err(jni_error)?;
            if java_string(env, value)?.as_deref() != Some(expected)
                || env.call_method(&info, jni::jni_str!("isMultiPackage"), jni::jni_sig!("()Z"), &[]).map_err(jni_error)?.z().map_err(jni_error)?
                || env.call_method(&info, jni::jni_str!("hasParentSessionId"), jni::jni_sig!("()Z"), &[]).map_err(jni_error)?.z().map_err(jni_error)?
                || env.call_method(&info, jni::jni_str!("isStaged"), jni::jni_sig!("()Z"), &[]).map_err(jni_error)?.z().map_err(jni_error)?
                || env.call_method(&info, jni::jni_str!("getMode"), jni::jni_sig!("()I"), &[]).map_err(jni_error)?.i().map_err(jni_error)? != 1
            { return Ok((SessionObservation::Ambiguous, None)); }
        }
        let session_id = env.call_method(&info, jni::jni_str!("getSessionId"), jni::jni_sig!("()I"), &[])
            .map_err(jni_error)?.i().map_err(jni_error)?;
        if session_id < 0 { return Err("Nieprawidłowy identyfikator sesji".into()); }
        let committed = env.call_method(&info, jni::jni_str!("isCommitted"), jni::jni_sig!("()Z"), &[])
            .map_err(jni_error)?.z().map_err(jni_error)?;
        Ok((if committed {
            SessionObservation::CommittedOrAwaitingConsent
        } else {
            SessionObservation::Uncommitted
        }, Some(session_id)))
    }).map_err(|e| e.0)
}

/* Native PackageInstaller staging. This is deliberately internal: the
 * caller must have checked the downloaded bytes and the installed + staged
 * certificates, package and versionCode immediately beforehand. The session
 * remains uncommitted until a durable Android status receiver exists.
 */
#[allow(dead_code)]
pub(crate) fn stage_verified_apk_session(
    apk: &std::path::Path,
    verified_identity: bool,
    coordinator_reserved: bool,
    expected_sha256: &str,
    hold: &crate::android_update_recovery::PendingHold,
    on_created: impl FnOnce(i32) -> Result<crate::android_update_install_journal::PendingInstall, String>,
) -> Result<crate::android_update_install_journal::PendingInstall, String> {
    use std::io::Read;
    use jni::objects::JValue;
    use sha2::{Digest, Sha256};

    if !verified_identity || !coordinator_reserved {
        return Err("Brak zweryfikowanego podpisu lub rezerwacji aktualizacji".into());
    }
    if expected_sha256.len() != 64 || !expected_sha256.bytes().all(|c|
        c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return Err("Nieprawidłowy SHA-256 APK".into());
    }
    let meta = std::fs::symlink_metadata(apk)
        .map_err(|_| "Brak pobranego APK")?;
    if !apk.is_absolute() || !meta.file_type().is_file()
        || !(1024..=200 * 1024 * 1024).contains(&meta.len()) {
        return Err("Nieprawidłowy plik APK do instalacji".into());
    }
    crate::jni_bridge::with_context(|env, context| {
    let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
        jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let allowed = env.call_method(&pm, jni::jni_str!("canRequestPackageInstalls"), jni::jni_sig!("()Z"), &[])
        .map_err(jni_error)?.z().map_err(jni_error)?;
    if !allowed { return Err("Android nie zezwolił na instalację aplikacji".into()); }
    let installer = env.call_method(&pm, jni::jni_str!("getPackageInstaller"),
        jni::jni_sig!("()Landroid/content/pm/PackageInstaller;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    if installer.is_null() { return Err("Brak Android PackageInstaller".into()); }
    if observe_own_session()? != SessionObservation::NoVisibleSession {
        return Err("Wcześniejsza sesja Android wymaga uzgodnienia".into());
    }
    let intent = hold.session_intent.as_ref().ok_or("Brak trwałego zamiaru sesji")?;
    if crate::android_update_recovery::load_pending()?.as_ref() != Some(hold)
        || crate::android_update_install_journal::load()?.is_some()
        || intent.apk_sha256 != expected_sha256
        || crate::android_update_install_evidence::collect(None)?.creation_baseline(intent.previous_version_code)?
            != (intent.install_times, intent.callback)
    { return Err("Zamiar sesji lub stan Androida zmienił się".into()); }
    let referrer = intent.referrer()?;
    let params = env.new_object(jni::jni_str!("android/content/pm/PackageInstaller$SessionParams"), jni::jni_sig!("(I)V"),
        &[JValue::Int(1)]).map_err(jni_error)?;
    let package_name = env.new_string(WORKER_PACKAGE_ID).map_err(jni_error)?;
    env.call_method(&params, jni::jni_str!("setAppPackageName"),
        jni::jni_sig!("(Ljava/lang/String;)V"), &[JValue::Object(package_name.as_ref())])
        .map_err(jni_error)?;
    // Internal URN identifying the wizard operation; no token, endpoint or
    // URL to retrieve. Require explicit Android consent as before.
    let referrer_text = env.new_string(&referrer).map_err(jni_error)?;
    let referrer_uri = env.call_static_method(jni::jni_str!("android/net/Uri"), jni::jni_str!("parse"), jni::jni_sig!("(Ljava/lang/String;)Landroid/net/Uri;"),
        &[JValue::Object(referrer_text.as_ref())]).map_err(jni_error)?.l().map_err(jni_error)?;
    env.call_method(&params, jni::jni_str!("setReferrerUri"), jni::jni_sig!("(Landroid/net/Uri;)V"), &[JValue::Object(&referrer_uri)])
        .map_err(jni_error)?;
    env.call_method(&params, jni::jni_str!("setRequireUserAction"), jni::jni_sig!("(I)V"), &[JValue::Int(1)]).map_err(jni_error)?;
    let id = env.call_method(&installer, jni::jni_str!("createSession"),
        jni::jni_sig!("(Landroid/content/pm/PackageInstaller$SessionParams;)I"),
        &[JValue::Object(&params)]).map_err(jni_error)?.i().map_err(jni_error)?;
    if id < 0 { return Err("Android zwrócił nieprawidłową sesję".into()); }

    if observe_own_session_details_for_referrer(Some(&referrer))? != (SessionObservation::Uncommitted, Some(id))
        || intent.callback.is_some_and(|(old, _)| old == id)
    { return Err("Niepotwierdzona tożsamość nowej sesji Android".into()); }
    // Checked write-once journal and readback BEFORE openWrite. On failure
    // preserve the session; do not write, commit or abandon blindly.
    let journal = on_created(id)?;
    crate::android_update_install_journal::verify_hold_binding(&journal, hold)?;
    if journal.cancellation_only() || journal.session_id != id
        || crate::android_update_install_journal::load()?.as_ref() != Some(&journal)
        || observe_own_session_details_for_referrer(Some(&referrer))? != (SessionObservation::Uncommitted, Some(id))
    { return Err("Niepotwierdzony zapis dokładnej sesji".into()); }
    // A copy/fsync error leaves the exact session and journals fenced.
    let result = (|| -> Result<(), String> {
        let session = env.call_method(&installer, jni::jni_str!("openSession"),
            jni::jni_sig!("(I)Landroid/content/pm/PackageInstaller$Session;"),
            &[JValue::Int(id)]).map_err(jni_error)?.l().map_err(jni_error)?;
        let result = (|| -> Result<(), String> {
            let entry = env.new_string("base.apk").map_err(jni_error)?;
            let stream = env.call_method(&session, jni::jni_str!("openWrite"),
                jni::jni_sig!("(Ljava/lang/String;JJ)Ljava/io/OutputStream;"),
                &[JValue::Object(entry.as_ref()), JValue::Long(0),
                    JValue::Long(meta.len() as i64)])
                .map_err(jni_error)?.l().map_err(jni_error)?;
            let copy_result = (|| -> Result<(), String> {
                // Re-open the private regular file only, never a supplied URI.
                // The caller's identity check and the digest below are both
                // mandatory before this uncommitted session can be trusted.
                let mut file = std::fs::File::open(apk)
                    .map_err(|_| "Nie można odczytać zweryfikowanego APK")?;
                let mut buffer = [0u8; 64 * 1024];
                let mut written = 0u64;
                let mut digest = Sha256::new();
                loop {
                    let count = file.read(&mut buffer)
                        .map_err(|_| "Nie można odczytać APK")?;
                    if count == 0 { break; }
                    written = written.checked_add(count as u64)
                        .ok_or("Nieprawidłowy rozmiar APK")?;
                    if written > meta.len() { return Err("APK zmienił rozmiar".into()); }
                    digest.update(&buffer[..count]);
                    let bytes = env.byte_array_from_slice(&buffer[..count])
                        .map_err(jni_error)?;
                    env.call_method(&stream, jni::jni_str!("write"), jni::jni_sig!("([BII)V"),
                        &[JValue::Object(bytes.as_ref()), JValue::Int(0),
                            JValue::Int(count as i32)]).map_err(jni_error)?;
                    // APKs can contain thousands of chunks; release every
                    // Java local reference before processing the next one.
                    env.delete_local_ref(bytes);
                }
                if written != meta.len() { return Err("APK jest niekompletny".into()); }
                if crate::hexfmt::hex(digest.finalize()) != expected_sha256 {
                    return Err("APK zmienił zawartość podczas przekazania Androidowi".into());
                }
                env.call_method(&session, jni::jni_str!("fsync"), jni::jni_sig!("(Ljava/io/OutputStream;)V"),
                    &[JValue::Object(&stream)]).map_err(jni_error)?;
                Ok(())
            })();
            let _ = env.call_method(&stream, jni::jni_str!("close"), jni::jni_sig!("()V"), &[]);
            copy_result
        })();
        let _ = env.call_method(&session, jni::jni_str!("close"), jni::jni_sig!("()V"), &[]);
        result
    })();
    result.map(|()| journal).map_err(crate::jni_bridge::JniFail::from)
    }).map_err(|e| e.0)
}


/// Cancel only a known, uncommitted session from the pre-journal crash gap.
/// The exact cancellation-only record MUST be durable before this call.
pub(crate) fn abandon_precommit_session(hold: &crate::android_update_recovery::PendingHold,
    journal: &crate::android_update_install_journal::PendingInstall) -> Result<(), String> {
    use jni::objects::JValue;
    use crate::android_update_install_evidence::{collect_for_intent, PrecommitAction};
    crate::android_update_install_journal::verify_hold_binding(journal, hold)?;
    let intent = hold.session_intent.as_ref().ok_or("Brak trwałego zamiaru sesji")?;
    let id = journal.session_id;
    if !journal.cancellation_only() || id < 0
        || crate::android_update_recovery::load_pending()?.as_ref() != Some(hold)
        || crate::android_update_install_journal::load()?.as_ref() != Some(journal)
        || collect_for_intent(intent)?.precommit_action(intent, Some(id)) != PrecommitAction::Abandon(id)
    { return Err("Brak dowodu do anulowania sesji".into()); }
    crate::jni_bridge::with_context(|env, context| {
    let pm = env.call_method(context, jni::jni_str!("getPackageManager"), jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let installer = env.call_method(&pm, jni::jni_str!("getPackageInstaller"), jni::jni_sig!("()Landroid/content/pm/PackageInstaller;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let session = env.call_method(&installer, jni::jni_str!("openSession"), jni::jni_sig!("(I)Landroid/content/pm/PackageInstaller$Session;"),
        &[JValue::Int(id)]).map_err(jni_error)?.l().map_err(jni_error)?;
    if session.is_null() { return Err("Nie można otworzyć dokładnej sesji do anulowania".into()); }
    let result = (|| -> Result<(), String> {
        if collect_for_intent(intent)?.precommit_action(intent, Some(id)) != PrecommitAction::Abandon(id)
        { return Err("Sesja zmieniła się przed anulowaniem".into()); }
        env.call_method(&session, jni::jni_str!("abandon"), jni::jni_sig!("()V"), &[]).map_err(jni_error)?;
        Ok(())
    })();
    let _ = env.call_method(&session, jni::jni_str!("close"), jni::jni_sig!("()V"), &[]);
    if env.exception_check() {
        env.exception_clear();
        return Err("Nie potwierdzono anulowania sesji Android".into());
    }
    result.map_err(crate::jni_bridge::JniFail::from)
    }).map_err(|e| e.0)
}

/// Commit only the named, still-uncommitted session of the currently installed
/// Worker. A private, non-exported Android receiver launches the OS consent
/// activity on STATUS_PENDING_USER_ACTION. This call means *submitted*, not
/// installed. Caller must have persisted the expected version+hold journal.
#[allow(dead_code)]
pub(crate) fn commit_staged_session(session_id: i32) -> Result<(), String> {
    use jni::objects::JValue;
    if session_id < 0 {
        return Err("Nieprawidłowy identyfikator instalacji".into());
    }
    let hold = crate::android_update_recovery::load_pending()?.ok_or("Brak rezerwacji")?;
    let journal = crate::android_update_install_journal::load()?.ok_or("Brak dziennika instalacji")?;
    crate::android_update_install_journal::verify_hold_binding(&journal, &hold)?;
    let intent = hold.session_intent.as_ref().ok_or("Brak trwałego zamiaru sesji")?;
    if journal.cancellation_only() || journal.session_id != session_id
        || observe_own_session_details_for_referrer(Some(&intent.referrer()?))?
            != (SessionObservation::Uncommitted, Some(session_id))
    { return Err("Sesja nie może zostać zatwierdzona".into()); }
    crate::jni_bridge::with_context(|env, context| {
    let pm = env.call_method(context, jni::jni_str!("getPackageManager"),
        jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let installer = env.call_method(&pm, jni::jni_str!("getPackageInstaller"),
        jni::jni_sig!("()Landroid/content/pm/PackageInstaller;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let info = env.call_method(&installer, jni::jni_str!("getSessionInfo"),
        jni::jni_sig!("(I)Landroid/content/pm/PackageInstaller$SessionInfo;"),
        &[JValue::Int(session_id)]).map_err(jni_error)?.l().map_err(jni_error)?;
    if info.is_null() { return Err("Android nie znalazł sesji APK".into()); }
    let pkg = env.call_method(&info, jni::jni_str!("getAppPackageName"),
        jni::jni_sig!("()Ljava/lang/String;"), &[]).map_err(jni_error)?.l().map_err(jni_error)?;
    let owner = env.call_method(&info, jni::jni_str!("getInstallerPackageName"),
        jni::jni_sig!("()Ljava/lang/String;"), &[]).map_err(jni_error)?.l().map_err(jni_error)?;
    if java_string(env, pkg)?.as_deref() != Some(WORKER_PACKAGE_ID)
        || java_string(env, owner)?.as_deref() != Some(WORKER_PACKAGE_ID) {
        return Err("Sesja nie należy do tej aplikacji".into());
    }
    if env.call_method(&info, jni::jni_str!("isCommitted"), jni::jni_sig!("()Z"), &[])
        .map_err(jni_error)?.z().map_err(jni_error)? {
        return Err("Sesja została już zatwierdzona".into());
    }
    let name = env.new_string(WORKER_PACKAGE_ID).map_err(jni_error)?;
    let receiver = env.new_string(
        "pl.marvin.aichessarena.worker.WorkerInstallStatusReceiver"
    ).map_err(jni_error)?;
    let action = env.new_string(
        "pl.marvin.aichessarena.worker.INSTALL_STATUS"
    ).map_err(jni_error)?;
    let intent = env.new_object(jni::jni_str!("android/content/Intent"), jni::jni_sig!("()V"), &[])
        .map_err(jni_error)?;
    env.call_method(&intent, jni::jni_str!("setClassName"),
        jni::jni_sig!("(Ljava/lang/String;Ljava/lang/String;)Landroid/content/Intent;"),
        &[JValue::Object(name.as_ref()), JValue::Object(receiver.as_ref())])
        .map_err(jni_error)?;
    env.call_method(&intent, jni::jni_str!("setAction"),
        jni::jni_sig!("(Ljava/lang/String;)Landroid/content/Intent;"),
        &[JValue::Object(action.as_ref())])
        .map_err(jni_error)?;
    // FLAG_MUTABLE is required: PackageInstaller fills status extras.
    // Explicit component prevents an implicit mutable PendingIntent.
    const FLAG_UPDATE_CURRENT: i32 = 0x08000000;
    const FLAG_MUTABLE: i32 = 0x02000000;
    let pending = env.call_static_method(jni::jni_str!("android/app/PendingIntent"), jni::jni_str!("getBroadcast"), jni::jni_sig!("(Landroid/content/Context;ILandroid/content/Intent;I)Landroid/app/PendingIntent;"),
        &[JValue::Object(context), JValue::Int(session_id),
          JValue::Object(&intent),
          JValue::Int(FLAG_UPDATE_CURRENT | FLAG_MUTABLE)])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    if pending.is_null() { return Err("Android nie przygotował odbiornika instalacji".into()); }
    let sender = env.call_method(&pending, jni::jni_str!("getIntentSender"),
        jni::jni_sig!("()Landroid/content/IntentSender;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    if sender.is_null() { return Err("Brak wyniku sesji instalatora".into()); }
    let session = env.call_method(&installer, jni::jni_str!("openSession"),
        jni::jni_sig!("(I)Landroid/content/pm/PackageInstaller$Session;"),
        &[JValue::Int(session_id)]).map_err(jni_error)?.l().map_err(jni_error)?;
    if session.is_null() { return Err("Nie można otworzyć sesji instalatora".into()); }
    let result = env.call_method(&session, jni::jni_str!("commit"),
        jni::jni_sig!("(Landroid/content/IntentSender;)V"), &[JValue::Object(&sender)])
        .map_err(jni_error);
    let _ = env.call_method(&session, jni::jni_str!("close"), jni::jni_sig!("()V"), &[]);
    result.map(|_| ()).map_err(crate::jni_bridge::JniFail::from)
    }).map_err(|e| e.0)
}


/// Drop the leftover session of an update whose target version already runs.
/// Android keeps such a session when the same APK was installed another way;
/// confirming it later would only reinstall. Only the exact own session.
pub(crate) fn abandon_superseded_session(session_id: i32, target_version_code: u64) -> Result<(), String> {
    use jni::objects::JValue;
    if session_id < 0
        || crate::android_update_package_manager::inspect_installed_worker_identity()?
            .long_version_code < target_version_code
        || observe_own_session_details()?.1 != Some(session_id)
    { return Err("Brak dowodu do zamknięcia zbędnej sesji".into()); }
    crate::jni_bridge::with_context(|env, context| {
    let pm = env.call_method(context, jni::jni_str!("getPackageManager"), jni::jni_sig!("()Landroid/content/pm/PackageManager;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let installer = env.call_method(&pm, jni::jni_str!("getPackageInstaller"), jni::jni_sig!("()Landroid/content/pm/PackageInstaller;"), &[])
        .map_err(jni_error)?.l().map_err(jni_error)?;
    let session = env.call_method(&installer, jni::jni_str!("openSession"), jni::jni_sig!("(I)Landroid/content/pm/PackageInstaller$Session;"),
        &[JValue::Int(session_id)]).map_err(jni_error)?.l().map_err(jni_error)?;
    if session.is_null() { return Err("Nie można otworzyć zbędnej sesji".into()); }
    let result = env.call_method(&session, jni::jni_str!("abandon"), jni::jni_sig!("()V"), &[])
        .map(|_| ()).map_err(jni_error);
    if env.exception_check() { env.exception_clear(); }
    let _ = env.call_method(&session, jni::jni_str!("close"), jni::jni_sig!("()V"), &[]);
    if env.exception_check() { env.exception_clear(); }
    result.map_err(crate::jni_bridge::JniFail::from)
    }).map_err(|e| e.0)
}

/// Read a callback from the app-private Android preferences, strictly bound
/// to the journaled session ID. No callback alone proves installation.
#[allow(dead_code)]
pub(crate) fn read_session_result(expected_session_id: i32) -> Result<Option<i32>, String> {
    if expected_session_id < 0 { return Err("Nieprawidłowy identyfikator sesji".into()); }
    match read_callback_snapshot()? {
        None => Ok(None),
        Some((id, status)) if id == expected_session_id => Ok(Some(status)),
        _ => Err("Callback Androida dotyczy innej instalacji".into()),
    }
}

pub(crate) fn read_callback_snapshot() -> Result<Option<(i32, i32)>, String> {
    use jni::objects::JValue;
    crate::jni_bridge::with_context_checked("Nie można odczytać callbacku instalatora", |env, context| {
        let pref_name = env.new_string("worker_android_installer_status_v1").map_err(jni_error)?;
        let prefs = env.call_method(context, jni::jni_str!("getSharedPreferences"),
            jni::jni_sig!("(Ljava/lang/String;I)Landroid/content/SharedPreferences;"),
            &[JValue::Object(pref_name.as_ref()), JValue::Int(0)])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        let map = env.call_method(&prefs, jni::jni_str!("getAll"), jni::jni_sig!("()Ljava/util/Map;"), &[])
            .map_err(jni_error)?.l().map_err(jni_error)?;
        if map.is_null() { return Err("Brak odczytu callbacku".into()); }
        let mut read = |key: &str| -> Result<Option<i32>, String> {
            let name = env.new_string(key).map_err(jni_error)?;
            let value = env.call_method(&map, jni::jni_str!("get"), jni::jni_sig!("(Ljava/lang/Object;)Ljava/lang/Object;"),
                &[JValue::Object(name.as_ref())]).map_err(jni_error)?.l().map_err(jni_error)?;
            if value.is_null() { return Ok(None); }
            if !env.is_instance_of(&value, jni::jni_str!("java/lang/Integer")).map_err(jni_error)? {
                return Err("Nieprawidłowy typ callbacku".into());
            }
            Ok(Some(env.call_method(&value, jni::jni_str!("intValue"), jni::jni_sig!("()I"), &[])
                .map_err(jni_error)?.i().map_err(jni_error)?))
        };
        match (read("session_id")?, read("installer_status")?) {
            (None, None) => Ok(None),
            (Some(id), Some(status)) if id >= 0 && (-1..=8).contains(&status) =>
                Ok(Some((id, status))),
            _ => Err("Niepełny lub nieznany callback instalatora".into()),
        }
    }).map_err(|e| e.0)
}

pub(crate) fn observation_is_terminal(_observation: SessionObservation) -> bool {
    // Even "no visible session" cannot prove success or safe cancellation.
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_session_observation_can_release_hold_or_confirm_install() {
        for observation in [
            SessionObservation::NoVisibleSession,
            SessionObservation::Uncommitted,
            SessionObservation::CommittedOrAwaitingConsent,
            SessionObservation::Ambiguous,
        ] {
            assert!(!observation_is_terminal(observation));
        }
    }
}
