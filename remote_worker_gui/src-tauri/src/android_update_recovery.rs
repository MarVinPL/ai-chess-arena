//! Private crash-recovery journal for coordinator update holds.
//!
//! Persist the 256-bit reservation secret BEFORE the HTTP reserve request.
//! The keyring entry cannot be read from webview JavaScript, preferences,
//! logs or app cache. If the credential store is unavailable, fail closed.
//! Do NOT automatically release a hold on startup: the system installer may
//! still be working. A future reconciler must check installation state first.

use serde::{Deserialize, Serialize};

#[cfg(not(target_os = "android"))]
const HOLD_SERVICE: &str = "pl.marvin.aichessarena.worker";
#[cfg(not(target_os = "android"))]
const HOLD_ACCOUNT: &str = "coordinator-update-hold-v1";

#[derive(Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(crate) struct InterruptedStopIdentity {
    pub(crate) job_id: String,
    pub(crate) request_id: String,
    pub(crate) lease_sha256: String,
    pub(crate) checkpoint_sha256: String,
}

fn hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b|
        b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl InterruptedStopIdentity {
    pub(crate) fn valid(&self) -> bool {
        (8..=96).contains(&self.job_id.len())
            && self.job_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
            && hex(&self.request_id, 32) && hex(&self.lease_sha256, 64)
            && hex(&self.checkpoint_sha256, 64)
    }
}

/// Optional extension of the existing encrypted PendingHold. No second vault
/// or journal, and idle records retain their exact historical serialization.
#[derive(Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(crate) struct InterruptedUpdate {
    pub(crate) schema_version: u8,
    pub(crate) stop: InterruptedStopIdentity,
    pub(crate) credential_generation: String,
    pub(crate) release_operation_id: String,
    pub(crate) apk_sha256: String,
    pub(crate) previous_version_code: u64,
    pub(crate) target_version_code: u64,
}

impl InterruptedUpdate {
    fn valid(&self) -> bool {
        self.schema_version == 1 && self.stop.valid()
            && hex(&self.credential_generation, 32)
            && hex(&self.release_operation_id, 64) && hex(&self.apk_sha256, 64)
            && self.previous_version_code > 0
            && self.target_version_code > self.previous_version_code
    }
}

/// Immutable pre-create intent in the existing encrypted hold. The random
/// correlation is NOT a capability, signature, URL to fetch or OS attestation.
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(crate) struct SessionIntent {
    pub(crate) schema_version: u8,
    pub(crate) correlation: String,
    pub(crate) credential_generation: String,
    pub(crate) release_operation_id: String,
    pub(crate) apk_sha256: String,
    pub(crate) previous_version_code: u64,
    pub(crate) target_version_code: u64,
    pub(crate) install_times: (i64, i64),
    pub(crate) callback: Option<(i32, i32)>,
}

impl SessionIntent {
    pub(crate) fn valid(&self) -> bool {
        self.schema_version == 1 && hex(&self.correlation, 32)
            && hex(&self.credential_generation, 32)
            && hex(&self.release_operation_id, 64) && hex(&self.apk_sha256, 64)
            && self.previous_version_code > 0 && self.target_version_code > self.previous_version_code
            && self.install_times.0 > 0 && self.install_times.1 >= self.install_times.0
            && self.callback.map_or(true, |(id, status)| id >= 0 && (0..=8).contains(&status))
    }

    #[cfg(target_os = "android")]
    pub(crate) fn referrer(&self) -> Result<String, String> {
        if !self.valid() { return Err("Nieprawidłowy zamiar utworzenia sesji".into()); }
        Ok(format!("urn:arena:worker-update:{}", self.correlation))
    }
}

#[derive(Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(crate) struct PendingHold {
    pub(crate) server: String,
    pub(crate) worker_id: String,
    pub(crate) hold_token: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) interrupted: Option<InterruptedUpdate>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) session_intent: Option<SessionIntent>,
}

impl PendingHold {
    pub(crate) fn session_intent_binding(&self) -> Result<Option<String>, String> {
        use sha2::{Digest, Sha256};
        if !valid_record(self) { return Err("Nieprawidłowa rezerwacja aktualizacji".into()); }
        if self.session_intent.is_none() { return Ok(None); }
        let raw = serde_json::to_vec(self).map_err(|_| "Nie można powiązać zamiaru sesji")?;
        let mut hash = Sha256::new();
        hash.update(b"arena-apk-session-intent-v1\0");
        hash.update(raw);
        Ok(Some(crate::hexfmt::hex(hash.finalize())))
    }

    /// Bind the whole native journal to the installer session. This digest is
    /// local recovery identity, not server attestation or APK verification.
    #[allow(dead_code)]
    pub(crate) fn interrupted_binding(&self) -> Result<Option<String>, String> {
        use sha2::{Digest, Sha256};
        if !valid_record(self) { return Err("Nieprawidłowa rezerwacja aktualizacji".into()); }
        if self.interrupted.is_none() { return Ok(None); }
        let raw = serde_json::to_vec(self).map_err(|_| "Nie można powiązać rezerwacji")?;
        let mut hash = Sha256::new();
        hash.update(b"arena-interrupted-install-v1\0");
        hash.update(raw);
        Ok(Some(crate::hexfmt::hex(hash.finalize())))
    }
}

fn valid_record(record: &PendingHold) -> bool {
    let Ok(url) = reqwest::Url::parse(&record.server) else {
        return false;
    };
    url.scheme() == "https"
        && url.host_str().is_some()
        && url.username().is_empty()
        && url.password().is_none()
        && url.query().is_none()
        && url.fragment().is_none()
        && url.port().is_none()
        && url.path() == "/"
        && (8..=96).contains(&record.worker_id.len())
        && record
            .worker_id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        && hex(&record.hold_token, 64)
        && record.interrupted.as_ref().map_or(true, |op| {
            op.valid() && url.as_str() == record.server
        })
        && record.session_intent.as_ref().map_or(true, |intent| {
            intent.valid() && record.interrupted.as_ref().map_or(true, |op|
                intent.credential_generation == op.credential_generation
                && intent.release_operation_id == op.release_operation_id
                && intent.apk_sha256 == op.apk_sha256
                && intent.previous_version_code == op.previous_version_code
                && intent.target_version_code == op.target_version_code)
        })
}

#[cfg(not(target_os = "android"))]
fn entry() -> Result<keyring::Entry, String> {
    keyring::Entry::new(HOLD_SERVICE, HOLD_ACCOUNT)
        .map_err(|_| "Systemowy magazyn rezerwacji jest niedostępny".into())
}

/// A missing entry is safe; unreadable/malformed entry is NOT treated as empty.
#[allow(dead_code)]
pub(crate) fn load_pending() -> Result<Option<PendingHold>, String> {
    #[cfg(target_os = "android")]
    let saved = match crate::credential_journal::read(crate::credential_vault::Slot::PendingHold)? {
        Some(value) => value,
        None => return Ok(None),
    };
    #[cfg(not(target_os = "android"))]
    let saved = match entry()?.get_password() {
        Ok(saved) => saved,
        Err(keyring::Error::NoEntry) => return Ok(None),
        Err(_) => return Err("Nie można odczytać zapisanej rezerwacji".into()),
    };
    let record: PendingHold = serde_json::from_str(&saved)
        .map_err(|_| "Uszkodzony zapis rezerwacji — wymaga uzgodnienia".to_string())?;
    if !valid_record(&record) {
        return Err("Nieprawidłowy zapis rezerwacji — wymaga uzgodnienia".into());
    }
    Ok(Some(record))
}

/// Never replace a previous pending transaction; its hold must be reconciled.
#[allow(dead_code)]
pub(crate) fn save_pending(record: &PendingHold) -> Result<(), String> {
    if !valid_record(record) {
        return Err("Nieprawidłowe dane rezerwacji".into());
    }
    if load_pending()?.is_some() {
        return Err("Poprzednia rezerwacja wymaga uzgodnienia".into());
    }
    let serialized = serde_json::to_string(record)
        .map_err(|_| "Nie można przygotować zapisu rezerwacji".to_string())?;
    #[cfg(target_os = "android")]
    crate::credential_journal::insert(crate::credential_vault::Slot::PendingHold, &serialized)?;
    #[cfg(not(target_os = "android"))]
    entry()?
        .set_password(&serialized)
        .map_err(|_| "Nie można trwale zapisać tokenu rezerwacji".to_string())?;
    // Verify persistent read-back before allowing the network reservation.
    if load_pending()?.as_ref() != Some(record) {
        return Err("Nie potwierdzono trwałego zapisu rezerwacji".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_hold_roundtrip_and_interrupted_binding_are_exact() {
        let raw = format!(r#"{{"server":"https://arena.example/","worker_id":"worker_12345678","hold_token":"{}"}}"#, "f".repeat(64));
        let mut record: PendingHold = serde_json::from_str(&raw).unwrap();
        assert_eq!(serde_json::to_string(&record).unwrap(), raw);
        assert!(record.interrupted_binding().unwrap().is_none());
        record.interrupted = Some(InterruptedUpdate {
            schema_version: 1,
            stop: InterruptedStopIdentity {
                job_id: "job_12345678".into(), request_id: "1".repeat(32),
                lease_sha256: "2".repeat(64), checkpoint_sha256: "3".repeat(64),
            },
            credential_generation: "4".repeat(32),
            release_operation_id: "5".repeat(64), apk_sha256: "6".repeat(64),
            previous_version_code: 1000, target_version_code: 1001,
        });
        let digest = record.interrupted_binding().unwrap().unwrap();
        let reread: PendingHold = serde_json::from_str(&serde_json::to_string(&record).unwrap()).unwrap();
        assert_eq!(reread.interrupted_binding().unwrap(), Some(digest.clone()));
        record.interrupted.as_mut().unwrap().release_operation_id = "7".repeat(64);
        assert_ne!(record.interrupted_binding().unwrap(), Some(digest));
        record.interrupted.as_mut().unwrap().stop.request_id = "x".repeat(32);
        assert!(record.interrupted_binding().is_err());
    }

    #[test]
    fn malformed_or_untrusted_hold_is_never_storable() {
        let record = PendingHold {
            server: "https://arena.example/".into(),
            worker_id: "worker_12345678".into(),
            hold_token: "f".repeat(64),
            interrupted: None, session_intent: None,
        };
        assert!(valid_record(&record));
        let mut invalid = record.clone();
        invalid.server = "http://arena.example/".into();
        assert!(!valid_record(&invalid));
        invalid = record.clone();
        invalid.server = "https://arena.example/evil".into();
        assert!(!valid_record(&invalid));
        invalid = record.clone();
        invalid.worker_id = "bad".into();
        assert!(!valid_record(&invalid));
        invalid = record;
        invalid.hold_token = "missing".into();
        assert!(!valid_record(&invalid));
    }
}
