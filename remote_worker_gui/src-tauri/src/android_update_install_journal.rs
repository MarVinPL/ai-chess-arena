//! Crash-safe journal for a submitted Android PackageInstaller session.
//! The package version check on relaunch is authoritative, never a callback.
use serde::{Deserialize, Serialize};

#[cfg(not(target_os = "android"))]
const ACCOUNT: &str = "android-package-install-v1";
#[cfg(not(target_os = "android"))]
const SERVICE: &str = "pl.marvin.aichessarena.worker";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PendingInstall {
    pub(crate) session_id: i32,
    pub(crate) previous_version_code: u64,
    pub(crate) target_version_code: u64,
    pub(crate) apk_sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) interrupted_hold_sha256: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) session_intent_sha256: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) recovery: Option<RecoveryKind>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum RecoveryKind { CancelBeforeCommit }

impl PendingInstall {
    pub(crate) fn cancellation_only(&self) -> bool {
        self.recovery == Some(RecoveryKind::CancelBeforeCommit)
    }

    #[cfg(any(target_os = "android", test))]
    /// Both normal and cancellation-only records bind the exact pre-create
    /// hold. A cancellation record can never authorize staging or commit.
    pub(crate) fn for_intent(hold: &crate::android_update_recovery::PendingHold,
        session_id: i32, recovery: Option<RecoveryKind>) -> Result<Self, String> {
        let intent = hold.session_intent.as_ref().ok_or("Brak trwałego zamiaru sesji")?;
        let record = Self { session_id, previous_version_code: intent.previous_version_code,
            target_version_code: intent.target_version_code, apk_sha256: intent.apk_sha256.clone(),
            interrupted_hold_sha256: hold.interrupted_binding()?,
            session_intent_sha256: hold.session_intent_binding()?, recovery };
        verify_hold_binding(&record, hold)?;
        Ok(record)
    }
}

fn valid(p: &PendingInstall) -> bool {
    (if p.cancellation_only() { p.session_id >= -1 && p.session_intent_sha256.is_some() }
     else { p.session_id >= 0 })
        && p.previous_version_code > 0
        && p.target_version_code > p.previous_version_code
        && p.apk_sha256.len() == 64
        && p.apk_sha256
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        && p.interrupted_hold_sha256.as_ref().map_or(true, |digest|
            digest.len() == 64 && digest.bytes().all(|b|
                b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
        && p.session_intent_sha256.as_ref().map_or(true, |digest|
            digest.len() == 64 && digest.bytes().all(|b|
                b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
}

/// Require the exact persisted operation before saving or releasing a session.
/// A legacy install cannot be paired with an interrupted hold, or vice versa.
#[allow(dead_code)]
pub(crate) fn verify_hold_binding(
    install: &PendingInstall, hold: &crate::android_update_recovery::PendingHold,
) -> Result<(), String> {
    if !valid(install) || install.interrupted_hold_sha256 != hold.interrupted_binding()?
        || install.session_intent_sha256 != hold.session_intent_binding()? {
        return Err("Dziennik instalacji dotyczy innej rezerwacji".into());
    }
    if let Some(intent) = &hold.session_intent {
        if install.apk_sha256 != intent.apk_sha256
            || install.previous_version_code != intent.previous_version_code
            || install.target_version_code != intent.target_version_code
            || intent.callback.is_some_and(|(id, _)| id == install.session_id)
        { return Err("Dziennik instalacji nie odpowiada zamiarowi sesji".into()); }
    }
    if let Some(op) = &hold.interrupted {
        if install.apk_sha256 != op.apk_sha256
            || install.previous_version_code != op.previous_version_code
            || install.target_version_code != op.target_version_code
        {
            return Err("Dziennik instalacji dotyczy innego APK".into());
        }
    }
    Ok(())
}

#[cfg(not(target_os = "android"))]
fn entry() -> Result<keyring::Entry, String> {
    keyring::Entry::new(SERVICE, ACCOUNT)
        .map_err(|_| "Niedostępny dziennik instalacji Android".into())
}

pub(crate) fn load() -> Result<Option<PendingInstall>, String> {
    #[cfg(target_os = "android")]
    let raw = match crate::credential_journal::read(crate::credential_vault::Slot::PendingInstall)?
    {
        Some(value) => value,
        None => return Ok(None),
    };
    #[cfg(not(target_os = "android"))]
    let raw = match entry()?.get_password() {
        Ok(v) => v,
        Err(keyring::Error::NoEntry) => return Ok(None),
        Err(_) => return Err("Nie można odczytać dziennika instalatora".into()),
    };
    let p: PendingInstall =
        serde_json::from_str(&raw).map_err(|_| "Uszkodzony dziennik instalacji".to_owned())?;
    if !valid(&p) {
        return Err("Nieprawidłowy dziennik instalacji".into());
    }
    Ok(Some(p))
}

/// Must be called before Session.commit(). Never overwrite an uncertain
/// previous installation; both the journal and hold survive process death.
#[cfg(target_os = "android")]
pub(crate) fn save(p: &PendingInstall) -> Result<(), String> {
    let _credential_guard = crate::credential_change_gate()?;
    let hold = crate::android_update_recovery::load_pending()?
        .ok_or("Brak rezerwacji dla instalacji")?;
    verify_hold_binding(p, &hold)?;
    if load()?.is_some() {
        return Err("Wcześniejsza instalacja wymaga uzgodnienia".into());
    }
    let raw = serde_json::to_string(p).map_err(|_| "Błąd dziennika".to_owned())?;
    #[cfg(target_os = "android")]
    crate::credential_journal::insert(crate::credential_vault::Slot::PendingInstall, &raw)?;
    #[cfg(not(target_os = "android"))]
    entry()?
        .set_password(&raw)
        .map_err(|_| "Nie zapisano dziennika instalacji".to_owned())?;
    if load()?.as_ref() != Some(p) {
        return Err("Nie potwierdzono zapisu instalacji".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn installation_journal_rejects_mismatched_interrupted_operation() {
        use crate::android_update_recovery::{PendingHold, InterruptedStopIdentity, InterruptedUpdate};
        let mut hold = PendingHold {
            server: "https://arena.example/".into(), worker_id: "worker_12345678".into(),
            hold_token: "a".repeat(64),
            interrupted: Some(InterruptedUpdate {
                schema_version: 1, stop: InterruptedStopIdentity {
                    job_id: "job_12345678".into(), request_id: "b".repeat(32),
                    lease_sha256: "c".repeat(64), checkpoint_sha256: "d".repeat(64),
                },
                credential_generation: "1".repeat(32),
                release_operation_id: "2".repeat(64), apk_sha256: "3".repeat(64),
                previous_version_code: 1000, target_version_code: 1001,
            }), session_intent: None,
        };
        let mut install = PendingInstall {
            session_id: 7, previous_version_code: 1000, target_version_code: 1001,
            apk_sha256: "3".repeat(64), interrupted_hold_sha256: hold.interrupted_binding().unwrap(),
            session_intent_sha256: None, recovery: None,
        };
        assert!(verify_hold_binding(&install, &hold).is_ok());
        install.target_version_code += 1;
        assert!(verify_hold_binding(&install, &hold).is_err());
        install.target_version_code -= 1;
        hold.hold_token = "f".repeat(64);
        assert!(verify_hold_binding(&install, &hold).is_err());
        hold.interrupted = None;
        assert!(verify_hold_binding(&install, &hold).is_err());
        install.interrupted_hold_sha256 = None;
        assert!(verify_hold_binding(&install, &hold).is_ok());
    }

    #[test]
    fn legacy_install_journal_serialization_is_unchanged() {
        let raw = format!(r#"{{"session_id":7,"previous_version_code":1000,"target_version_code":1001,"apk_sha256":"{}"}}"#, "a".repeat(64));
        let journal: PendingInstall = serde_json::from_str(&raw).unwrap();
        assert_eq!(serde_json::to_string(&journal).unwrap(), raw);
        assert!(journal.interrupted_hold_sha256.is_none());
    }

    #[test]
    fn intent_records_bind_both_paths_and_distinguish_cancel_only() {
        use crate::android_update_recovery::{PendingHold, SessionIntent};
        let mut hold = PendingHold { server: "https://arena.example/".into(),
            worker_id: "worker_12345678".into(), hold_token: "a".repeat(64), interrupted: None,
            session_intent: Some(SessionIntent { schema_version: 1, correlation: "1".repeat(32),
                credential_generation: "2".repeat(32), release_operation_id: "3".repeat(64),
                apk_sha256: "4".repeat(64), previous_version_code: 10, target_version_code: 11,
                install_times: (1,2), callback: Some((3,0)), }) };
        let normal = PendingInstall::for_intent(&hold,7,None).unwrap();
        let cancel = PendingInstall::for_intent(&hold,7,Some(RecoveryKind::CancelBeforeCommit)).unwrap();
        let empty = PendingInstall::for_intent(&hold,-1,Some(RecoveryKind::CancelBeforeCommit)).unwrap();
        assert!(!normal.cancellation_only());
        assert!(cancel.cancellation_only() && empty.cancellation_only());
        assert_ne!(normal,cancel);
        assert!(PendingInstall::for_intent(&hold,-1,None).is_err());
        assert!(PendingInstall::for_intent(&hold,-2,Some(RecoveryKind::CancelBeforeCommit)).is_err());
        assert!(PendingInstall::for_intent(&hold,3,None).is_err());
        for record in [&normal,&cancel,&empty] {
            let round: PendingInstall = serde_json::from_str(&serde_json::to_string(record).unwrap()).unwrap();
            assert_eq!(&round,record);
            assert!(verify_hold_binding(&round,&hold).is_ok());
        }
        hold.hold_token = "b".repeat(64);
        assert!(verify_hold_binding(&normal,&hold).is_err());
        hold.hold_token = "a".repeat(64);
        hold.session_intent.as_mut().unwrap().correlation = "5".repeat(32);
        assert!(verify_hold_binding(&cancel,&hold).is_err());
        hold.session_intent = None;
        assert!(verify_hold_binding(&empty,&hold).is_err());
    }

    #[test]
    fn journal_rejects_bad_versions_digest_and_session() {
        let mut p = PendingInstall {
            session_id: 3,
            previous_version_code: 1000,
            target_version_code: 1001,
            apk_sha256: "a".repeat(64),
            interrupted_hold_sha256: None, session_intent_sha256: None, recovery: None,
        };
        assert!(valid(&p));
        p.target_version_code = 1000;
        assert!(!valid(&p));
        p.target_version_code = 1001;
        p.session_id = -1;
        assert!(!valid(&p));
        p.session_id = 3;
        p.apk_sha256 = "not-a-digest".into();
        assert!(!valid(&p));
    }
}
