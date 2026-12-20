//! Native boundary for a machine credential bound to one coordinator and Worker.
use serde::{Deserialize, Serialize};
use std::sync::Mutex;

static OPERATIONS: Mutex<()> = Mutex::new(());

pub(crate) trait Backend {
    fn read(&self) -> Result<Option<String>, String>;
    fn write(&self, value: &str) -> Result<(), String>;
    fn delete(&self) -> Result<(), String>;
}

pub(crate) struct CredentialVault<B> {
    backend: B,
    operations: &'static Mutex<()>,
}

fn valid(value: &str) -> bool {
    (24..=512).contains(&value.len())
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

const RECORD_LIMIT: usize = 1024;
const INVALID_RECORD: &str = "Nieprawidłowy rekord poświadczenia Workera";

pub(crate) fn coordinator_url(server: &str) -> Result<reqwest::Url, String> {
    let url = reqwest::Url::parse(server).map_err(|_| "Nieprawidłowy adres HTTPS")?;
    if url.scheme() != "https" || url.host_str().is_none()
        || !url.username().is_empty() || url.password().is_some()
        || url.query().is_some() || url.fragment().is_some()
        || url.port().is_some() || url.path() != "/"
        || url.origin().ascii_serialization().len() > 261
    {
        return Err("Wymagany główny adres serwera HTTPS bez portu".into());
    }
    Ok(url)
}

#[derive(Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct CredentialTarget {
    origin: String,
    worker_id: String,
}

impl CredentialTarget {
    fn new(server: &str, worker_id: &str) -> Result<Self, String> {
        if !(8..=96).contains(&worker_id.len())
            || !worker_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        {
            return Err("Nieprawidłowy identyfikator Workera".into());
        }
        let origin = coordinator_url(server)?.origin().ascii_serialization();
        Ok(Self { origin, worker_id: worker_id.into() })
    }
}

#[derive(Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct CredentialRecord {
    version: u8,
    target: CredentialTarget,
    token: String,
    generation: String,
}

enum RecordFailure {
    Oversize,
    Malformed,
    Unsupported,
    Invalid,
    Target(String),
}

impl RecordFailure {
    fn message(self) -> String {
        match self {
            Self::Target(message) => message,
            _ => INVALID_RECORD.into(),
        }
    }

    #[cfg(any(target_os = "android", test))]
    fn observation(&self, raw: &str) -> crate::credential_diagnostic::Observation {
        use crate::credential_diagnostic::Observation;
        match self {
            Self::Malformed if valid(raw) => Observation::LegacyUnbound,
            Self::Unsupported => Observation::RecordVersionUnsupported,
            _ => Observation::RecordInvalid,
        }
    }
}

fn parse_record(raw: &str) -> Result<CredentialRecord, RecordFailure> {
    if raw.len() > RECORD_LIMIT { return Err(RecordFailure::Oversize); }
    let record: CredentialRecord = serde_json::from_str(raw).map_err(|_| RecordFailure::Malformed)?;
    if record.version != 1 { return Err(RecordFailure::Unsupported); }
    if !valid(&record.token)
        || record.generation.len() != 32
        || !record.generation.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || CredentialTarget::new(&record.target.origin, &record.target.worker_id)
            .map_err(RecordFailure::Target)? != record.target
    {
        return Err(RecordFailure::Invalid);
    }
    Ok(record)
}

#[cfg(any(target_os = "android", test))]
pub(crate) struct VerifiedRegistration {
    target: CredentialTarget,
    token: String,
    previous_generation: Option<String>,
}

impl<B: Backend> CredentialVault<B> {
    pub(crate) fn new(backend: B) -> Self {
        Self { backend, operations: &OPERATIONS }
    }

    fn read_optional(&self) -> Result<Option<CredentialRecord>, String> {
        let _guard = self.operations.lock()
            .map_err(|_| "Magazyn poświadczeń niedostępny")?;
        self.checked_read()
    }

    pub(crate) fn has_credential(&self) -> Result<bool, String> {
        Ok(self.read_optional()?.is_some())
    }

    fn checked_read(&self) -> Result<Option<CredentialRecord>, String> {
        let Some(raw) = self.backend.read()? else { return Ok(None); };
        parse_record(&raw).map(Some).map_err(RecordFailure::message)
    }

    /// The existing status read, with a redacted side result. Never performs a
    /// second read or returns a credential through the observation interface.
    #[cfg(any(target_os = "android", test))]
    pub(crate) fn observed_credential_state(
        &self,
        read: impl FnOnce(&B) -> (Result<Option<String>, String>, crate::credential_diagnostic::Observation),
    ) -> (Result<bool, String>, crate::credential_diagnostic::Observation) {
        use crate::credential_diagnostic::Observation;
        let _guard = match self.operations.lock() {
            Ok(guard) => guard,
            Err(_) => return (Err("Magazyn poświadczeń niedostępny".into()), Observation::StorageUnavailable),
        };
        let (result, failure) = read(&self.backend);
        match result {
            Err(error) => (Err(error), match failure {
                Observation::None | Observation::Saved => Observation::Unknown,
                other => other,
            }),
            // SharedPreferences can conflate an unreadable file and absence.
            Ok(None) => (Ok(false), Observation::Unknown),
            Ok(Some(raw)) => match parse_record(&raw) {
                Ok(_) => (Ok(true), Observation::Saved),
                Err(error) => {
                    let observation = error.observation(&raw);
                    (Err(error.message()), observation)
                }
            },
        }
    }

    pub(crate) fn get_password(&self, server: &str, worker_id: &str) -> Result<String, String> {
        let target = CredentialTarget::new(server, worker_id)?;
        let record = self.read_optional()?.ok_or("Brak zapisanego tokenu")?;
        if record.target != target {
            return Err("Zapisane poświadczenie dotyczy innego adresu HTTPS lub Worker ID".into());
        }
        Ok(record.token)
    }

    /// Return the bound secret and its non-secret generation from one checked record.
    /// The caller must retain the existing credential-use permit through the request.
    #[cfg(any(target_os = "android", test))]
    pub(crate) fn bound_password(&self, server: &str, worker_id: &str) -> Result<(String, String), String> {
        let target = CredentialTarget::new(server, worker_id)?;
        let record = self.read_optional()?.ok_or("Brak zapisanego tokenu")?;
        if record.target != target {
            return Err("Zapisane poświadczenie dotyczy innego adresu HTTPS lub Worker ID".into());
        }
        Ok((record.token, record.generation))
    }

    #[cfg(any(not(target_os = "android"), test))]
    pub(crate) fn set_password(
        &self, server: &str, worker_id: &str, token: &str,
        check: impl FnOnce() -> Result<(), String>,
    ) -> Result<(), String> {
        let _guard = self.operations.lock().map_err(|_| "Magazyn poświadczeń niedostępny")?;
        check()?;
        let target = CredentialTarget::new(server, worker_id)?;
        if self.checked_read()?.is_some_and(|record| record.target != target) {
            return Err("Zapisane poświadczenie dotyczy innego adresu HTTPS lub Worker ID".into());
        }
        self.write_record(target, token)
    }

    fn write_record(&self, target: CredentialTarget, token: &str) -> Result<(), String> {
        if !valid(token) { return Err("Nieprawidłowy format tokenu".into()); }
        let mut generation = [0u8; 16];
        getrandom::fill(&mut generation).map_err(|_| "Nie można wygenerować ID poświadczenia")?;
        let generation = generation.iter().map(|b| format!("{b:02x}")).collect();
        let record = CredentialRecord { version: 1, target, token: token.into(), generation };
        let raw = serde_json::to_string(&record).map_err(|_| INVALID_RECORD)?;
        if raw.len() > RECORD_LIMIT { return Err(INVALID_RECORD.into()); }
        self.backend.write(&raw)
            .map_err(|_| "Nie udało się zapisać poświadczenia w systemowym magazynie")?;
        if self.checked_read()?.as_ref() != Some(&record) {
            return Err("Nie udało się potwierdzić zapisu poświadczenia".into());
        }
        Ok(())
    }

    /// Commit only a registration authenticated against the same stored generation.
    #[cfg(any(target_os = "android", test))]
    pub(crate) fn commit_registration(
        &self, verified: VerifiedRegistration,
        check_new: impl FnOnce() -> Result<(), String>,
        check_replacement: impl FnOnce() -> Result<(), String>,
    ) -> Result<(), String> {
        let _guard = self.operations.lock().map_err(|_| "Magazyn poświadczeń niedostępny")?;
        let current = self.checked_read()?;
        if current.as_ref().map(|record| &record.generation) != verified.previous_generation.as_ref() {
            return Err("Poświadczenie Workera zmieniło się podczas rejestracji".into());
        }
        if let Some(current) = current {
            if current.target != verified.target {
                return Err("Zapisane poświadczenie dotyczy innego adresu HTTPS lub Worker ID".into());
            }
            if current.token == verified.token { return Ok(()); }
            check_replacement()?;
        } else {
            check_new()?;
        }
        self.write_record(verified.target, &verified.token)
    }

    #[cfg(any(target_os = "android", test))]
    pub(crate) async fn authenticate_registration(
        &self, server: &str, worker_id: &str, token: &str,
        authenticate: impl std::future::Future<Output = Result<bool, String>>,
    ) -> Result<VerifiedRegistration, String> {
        let target = CredentialTarget::new(server, worker_id)?;
        if !valid(token) { return Err("Nieprawidłowy format tokenu".into()); }
        let previous_generation = match self.read_optional()? {
            Some(record) if record.target == target => Some(record.generation),
            Some(_) => return Err("Zapisane poświadczenie dotyczy innego adresu HTTPS lub Worker ID".into()),
            None => None,
        };
        if !authenticate.await? {
            return Err("Arena odrzuciła token dla tego identyfikatora Workera".into());
        }
        Ok(VerifiedRegistration { target, token: token.into(), previous_generation })
    }

    pub(crate) fn delete_credential(
        &self,
        check: impl FnOnce() -> Result<(), String>,
    ) -> Result<(), String> {
        let _guard = self
            .operations
            .lock()
            .map_err(|_| "Magazyn poświadczeń niedostępny")?;
        check()?;
        // A bare token written by Worker 0.1.5 (before target-bound records) is
        // not a parseable record. It may be removed so that a fresh token can be
        // registered; every other unreadable or invalid record still blocks.
        if let Some(raw) = self.backend.read()? {
            match parse_record(&raw) {
                Ok(_) => {}
                Err(RecordFailure::Malformed) if valid(&raw) => {}
                Err(failure) => return Err(failure.message()),
            }
        }
        self.backend.delete()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const SERVER: &str = "https://arena.example.com";
    const WORKER: &str = "worker_test01";
    #[derive(Default)]
    struct Fake(Mutex<Option<String>>);
    impl Backend for Fake {
        fn read(&self) -> Result<Option<String>, String> {
            Ok(self.0.lock().unwrap().clone())
        }
        fn write(&self, value: &str) -> Result<(), String> {
            *self.0.lock().unwrap() = Some(value.into());
            Ok(())
        }
        fn delete(&self) -> Result<(), String> {
            *self.0.lock().unwrap() = None;
            Ok(())
        }
    }
    fn vault() -> CredentialVault<Fake> {
        CredentialVault::new(Fake::default())
    }
    #[test]
    fn passive_status_is_equivalent_and_reads_once_without_mutation() {
        use crate::credential_diagnostic::Observation;
        use std::sync::atomic::{AtomicUsize, Ordering};
        struct Counted {
            record: Result<Option<String>, String>,
            reads: AtomicUsize,
        }
        impl Backend for Counted {
            fn read(&self) -> Result<Option<String>, String> {
                self.reads.fetch_add(1, Ordering::Relaxed);
                self.record.clone()
            }
            fn write(&self, _: &str) -> Result<(), String> {
                panic!("status must never write")
            }
            fn delete(&self) -> Result<(), String> {
                panic!("status must never delete")
            }
        }
        let good = serde_json::json!({
            "version":1,"target":{"origin":SERVER,"worker_id":WORKER},
            "token":"x".repeat(43),"generation":"1".repeat(32)
        }).to_string();
        let other_version = good.replace("\"version\":1", "\"version\":2");
        let duplicate_version = good.replace("\"version\":1", "\"version\":2,\"version\":1");
        let wrong_target = good.replace(SERVER, "http://arena.example.com");
        let cases = [
            (Ok(None), Observation::Unknown, Observation::Unknown),
            (Ok(Some(good.clone())), Observation::Unknown, Observation::Saved),
            (Ok(Some("x".repeat(24))), Observation::Unknown, Observation::LegacyUnbound),
            (Ok(Some("x".repeat(512))), Observation::Unknown, Observation::LegacyUnbound),
            (Ok(Some("x".repeat(23))), Observation::Unknown, Observation::RecordInvalid),
            (Ok(Some("x".repeat(513))), Observation::Unknown, Observation::RecordInvalid),
            (Ok(Some(format!(" {}", "x".repeat(43)))), Observation::Unknown, Observation::RecordInvalid),
            (Ok(Some("\"aaaaaaaaaaaaaaaaaaaaaaaa\"".into())), Observation::Unknown, Observation::RecordInvalid),
            (Ok(Some("x".repeat(1025))), Observation::Unknown, Observation::RecordInvalid),
            (Ok(Some(other_version)), Observation::Unknown, Observation::RecordVersionUnsupported),
            (Ok(Some(duplicate_version)), Observation::Unknown, Observation::RecordInvalid),
            (Ok(Some(wrong_target)), Observation::Unknown, Observation::RecordInvalid),
            (Err("generic native error".into()), Observation::EnvelopeInvalid, Observation::EnvelopeInvalid),
            (Err("generic native error".into()), Observation::KeyUnavailable, Observation::KeyUnavailable),
            (Err("generic native error".into()), Observation::DecryptFailed, Observation::DecryptFailed),
            (Err("generic native error".into()), Observation::CommitUncertain, Observation::CommitUncertain),
            (Err("generic native error".into()), Observation::JniError, Observation::JniError),
            (Err("generic native error".into()), Observation::StorageUnavailable, Observation::StorageUnavailable),
            (Err("generic native error".into()), Observation::Unknown, Observation::Unknown),
            (Err("generic native error".into()), Observation::Saved, Observation::Unknown),
            (Err("generic native error".into()), Observation::None, Observation::Unknown),
        ];
        for (raw, native, expected) in cases {
            let vault = CredentialVault::new(Counted { record: raw.clone(), reads: AtomicUsize::new(0) });
            let baseline = vault.has_credential();
            assert_eq!(vault.backend.reads.load(Ordering::Relaxed), 1);
            let (observed, reason) = vault.observed_credential_state(|backend| (backend.read(), native));
            assert_eq!(observed, baseline);
            assert_eq!(reason, expected);
            assert_eq!(vault.backend.reads.load(Ordering::Relaxed), 2);
            assert_eq!(vault.backend.record, raw);
        }
    }

    #[test]
    fn passive_read_poisoned_gate_is_unavailable_without_backend_access() {
        use crate::credential_diagnostic::Observation;
        // Never poison the process-wide operations gate used by other tests.
        let gate: &'static Mutex<()> = Box::leak(Box::new(Mutex::new(())));
        let _ = std::thread::spawn(move || {
            let _guard = gate.lock().unwrap();
            panic!("synthetic poisoned gate");
        }).join();
        let vault = CredentialVault { backend: Fake::default(), operations: gate };
        let (result, code) = vault.observed_credential_state(|_| panic!("must not read"));
        assert!(result.is_err());
        assert_eq!(code, Observation::StorageUnavailable);
    }

    #[test]
    fn telemetry_binding_uses_same_checked_record_and_real_rotation() {
        let vault = vault();
        let first = "a".repeat(43);
        let replacement = "b".repeat(43);
        vault.commit_registration(verify(&vault, &first), || Ok(()), || Ok(())).unwrap();
        let (secret, generation) = vault.bound_password(SERVER, WORKER).unwrap();
        assert_eq!(secret, first);
        assert_eq!(generation.len(), 32);
        assert!(vault.bound_password("https://other.example.com", WORKER).is_err());
        assert!(vault.bound_password(SERVER, "other_worker").is_err());
        vault.commit_registration(verify(&vault, &first), || Ok(()), || Ok(())).unwrap();
        assert_eq!(vault.bound_password(SERVER, WORKER).unwrap().1, generation);
        vault.commit_registration(verify(&vault, &replacement), || Ok(()), || Ok(())).unwrap();
        let (secret, next) = vault.bound_password(SERVER, WORKER).unwrap();
        assert_eq!(secret, replacement);
        assert_ne!(next, generation);
        vault.delete_credential(|| Ok(())).unwrap();
        assert!(vault.bound_password(SERVER, WORKER).is_err());
    }

    #[test]
    fn legacy_bare_token_can_be_deleted_but_other_invalid_records_cannot() {
        let v = vault();
        *v.backend.0.lock().unwrap() = Some("L".repeat(40));
        assert!(v.read_optional().is_err());
        v.delete_credential(|| Ok(())).unwrap();
        assert!(v.backend.0.lock().unwrap().is_none());
        for bad in ["short", "{\"version\":2}", "!".repeat(40).as_str()] {
            *v.backend.0.lock().unwrap() = Some(bad.into());
            assert!(v.delete_credential(|| Ok(())).is_err());
            assert_eq!(v.backend.0.lock().unwrap().as_deref(), Some(bad));
        }
        *v.backend.0.lock().unwrap() = Some("L".repeat(40));
        assert!(v.delete_credential(|| Err("pending".into())).is_err());
        assert!(v.backend.0.lock().unwrap().is_some());
    }

    #[test]
    fn absence_corruption_and_backend_failure_are_distinct() {
        let v = vault();
        assert!(v.read_optional().unwrap().is_none());
        *v.backend.0.lock().unwrap() = Some("invalid".into());
        assert!(v.read_optional().is_err());
        assert!(v.set_password(SERVER, WORKER, &"a".repeat(32), || Ok(())).is_err());
        assert!(v.delete_credential(|| Ok(())).is_err());
        assert_eq!(v.backend.0.lock().unwrap().as_deref(), Some("invalid"));
        struct Broken;
        impl Backend for Broken {
            fn read(&self) -> Result<Option<String>, String> {
                Err("unavailable".into())
            }
            fn write(&self, _: &str) -> Result<(), String> {
                Err("commit failed".into())
            }
            fn delete(&self) -> Result<(), String> {
                Err("commit failed".into())
            }
        }
        let broken = CredentialVault::new(Broken);
        assert!(broken.read_optional().is_err());
        assert!(broken.set_password(SERVER, WORKER, &"a".repeat(32), || Ok(())).is_err());
        assert!(broken.delete_credential(|| Ok(())).is_err());
    }
    fn verify(vault: &CredentialVault<Fake>, token: &str) -> VerifiedRegistration {
        tauri::async_runtime::block_on(vault.authenticate_registration(
            SERVER, WORKER, token, std::future::ready(Ok(true)),
        )).unwrap()
    }

    #[test]
    fn registration_only_persists_after_authentication_and_respects_journals() {
        let vault = vault();
        let token = "a".repeat(43);
        let other = "b".repeat(43);
        let authenticate = |result| {
            tauri::async_runtime::block_on(vault.authenticate_registration(
                SERVER, WORKER, &token, std::future::ready(result),
            ))
        };
        assert!(authenticate(Ok(false)).is_err());
        assert!(authenticate(Err("offline".into())).is_err());
        assert!(!vault.has_credential().unwrap());
        let verified = authenticate(Ok(true)).unwrap();
        assert!(!vault.has_credential().unwrap());
        assert!(vault.commit_registration(
            verified, || Err("journal conflict".into()), || Ok(()),
        ).is_err());
        assert!(!vault.has_credential().unwrap());
        vault.commit_registration(verify(&vault, &token), || Ok(()), || Ok(())).unwrap();
        let first = vault.backend.read().unwrap();
        vault.commit_registration(
            verify(&vault, &token), || panic!("already set"), || panic!("no replacement"),
        ).unwrap();
        assert_eq!(vault.backend.read().unwrap(), first);
        assert!(vault.commit_registration(
            verify(&vault, &other), || panic!("new record"), || Err("journal conflict".into()),
        ).is_err());
        assert_eq!(vault.get_password(SERVER, WORKER), Ok(token));
        let original_generation = vault.read_optional().unwrap().unwrap().generation;
        vault.commit_registration(verify(&vault, &other), || panic!("new record"), || Ok(())).unwrap();
        assert_eq!(vault.get_password(SERVER, WORKER), Ok(other));
        assert_ne!(vault.read_optional().unwrap().unwrap().generation, original_generation);
    }

    #[test]
    fn registration_rechecks_generation_after_await_and_rejects_unavailable_storage() {
        let vault = vault();
        let token = "a".repeat(43);
        let other = "b".repeat(43);
        let stale = tauri::async_runtime::block_on(vault.authenticate_registration(
            SERVER, WORKER, &token, async {
                vault.set_password(SERVER, WORKER, &other, || Ok(())).unwrap();
                Ok(true)
            },
        )).unwrap();
        assert!(vault.commit_registration(stale, || Ok(()), || Ok(())).is_err());
        assert_eq!(vault.get_password(SERVER, WORKER), Ok(other));
        *vault.backend.0.lock().unwrap() = Some("corrupt".into());
        assert!(tauri::async_runtime::block_on(vault.authenticate_registration(
            SERVER, WORKER, &token, async { panic!("must stop before transport") },
        )).is_err());
    }

    #[test]
    fn concurrent_first_registration_never_overwrites_winner() {
        use std::sync::{Arc, Barrier};
        let vault = Arc::new(vault());
        let barrier = Arc::new(Barrier::new(2));
        let handles: Vec<_> = ['a', 'b'].into_iter().map(|ch| {
            let vault = Arc::clone(&vault);
            let barrier = Arc::clone(&barrier);
            std::thread::spawn(move || {
                let token = ch.to_string().repeat(43);
                let verified = verify(&vault, &token);
                barrier.wait();
                let result = vault.commit_registration(verified, || Ok(()), || Ok(()));
                (token, result)
            })
        }).collect();
        let results: Vec<_> = handles.into_iter().map(|h| h.join().unwrap()).collect();
        assert_eq!(results.iter().filter(|(_, r)| r.is_ok()).count(), 1);
        let winner = results.iter().find(|(_, r)| r.is_ok()).unwrap();
        assert_eq!(vault.get_password(SERVER, WORKER).unwrap(), winner.0);
    }

    #[test]
    fn mutation_failure_is_not_reported_as_success_or_absence() {
        use std::sync::atomic::{AtomicBool, Ordering};
        struct Faulty {
            value: Mutex<Option<String>>,
            unavailable: AtomicBool,
        }
        impl Backend for Faulty {
            fn read(&self) -> Result<Option<String>, String> {
                if self.unavailable.load(Ordering::SeqCst) { return Err("uncertain".into()); }
                Ok(self.value.lock().unwrap().clone())
            }
            fn write(&self, _: &str) -> Result<(), String> {
                self.unavailable.store(true, Ordering::SeqCst);
                Err("commit failed".into())
            }
            fn delete(&self) -> Result<(), String> {
                self.unavailable.store(true, Ordering::SeqCst);
                Err("commit failed".into())
            }
        }
        for delete in [false, true] {
            let original = "a".repeat(43);
            let original_vault = vault();
            original_vault.set_password(SERVER, WORKER, &original, || Ok(())).unwrap();
            let encoded = original_vault.backend.read().unwrap();
            let vault = CredentialVault::new(Faulty {
                value: Mutex::new(encoded.clone()),
                unavailable: AtomicBool::new(false),
            });
            let result = if delete { vault.delete_credential(|| Ok(())) }
                else { vault.set_password(SERVER, WORKER, &"b".repeat(43), || Ok(())) };
            assert!(result.is_err());
            assert!(vault.read_optional().is_err());
            assert!(tauri::async_runtime::block_on(vault.authenticate_registration(
                SERVER, WORKER, &original, async { panic!("unavailable storage must block network") },
            )).is_err());
            assert_eq!(*vault.backend.value.lock().unwrap(), encoded);
        }
    }

    #[test]
    fn stored_binding_survives_reopen_and_rejects_changed_destination_before_network() {
        let first = vault();
        let token = "a".repeat(43);
        first.commit_registration(verify(&first, &token), || Ok(()), || Ok(())).unwrap();
        let record = first.backend.read().unwrap();
        let reopened = CredentialVault::new(Fake(Mutex::new(record)));
        assert_eq!(reopened.get_password("https://ARENA.example.com:443/", WORKER), Ok(token.clone()));
        for (server, worker) in [
            ("https://different.example.com", WORKER),
            (SERVER, "worker_test02"),
            ("https://arena.example.com:444", WORKER),
            ("http://arena.example.com", WORKER),
        ] {
            assert!(reopened.get_password(server, worker).is_err());
            assert!(tauri::async_runtime::block_on(reopened.authenticate_registration(
                server, worker, &token, async { panic!("must stop before transport") },
            )).is_err());
        }
    }

    #[test]
    fn unbound_records_are_inaccessible_and_preserved() {
        let plain = "a".repeat(43);
        let vault = CredentialVault::new(Fake(Mutex::new(Some(plain.clone()))));
        assert!(vault.get_password(SERVER, WORKER).is_err());
        assert!(tauri::async_runtime::block_on(vault.authenticate_registration(
            SERVER, WORKER, &plain, async { panic!("unbound record must block network") },
        )).is_err());
        assert_eq!(vault.backend.read().unwrap().as_deref(), Some(plain.as_str()));
    }

    #[test]
    fn a_write_without_persistent_readback_is_not_a_success() {
        struct LostWrite;
        impl Backend for LostWrite {
            fn read(&self) -> Result<Option<String>, String> { Ok(None) }
            fn write(&self, _: &str) -> Result<(), String> { Ok(()) }
            fn delete(&self) -> Result<(), String> { Ok(()) }
        }
        let vault = CredentialVault::new(LostWrite);
        let token = "a".repeat(43);
        assert!(vault.set_password(SERVER, WORKER, &token, || Ok(())).is_err());
        assert!(!vault.has_credential().unwrap());
    }

    #[test]
    fn lifecycle_and_rotation() {
        let v = vault();
        assert!(v.get_password(SERVER, WORKER).is_err());
        for token in ["a".repeat(24), "b".repeat(512)] {
            v.set_password(SERVER, WORKER, &token, || Ok(())).unwrap();
            assert_eq!(v.get_password(SERVER, WORKER).unwrap(), token);
        }
        v.delete_credential(|| Ok(())).unwrap();
        v.delete_credential(|| Ok(())).unwrap();
        assert!(v.get_password(SERVER, WORKER).is_err());
    }
    #[test]
    fn rejects_invalid_and_pending_mutations() {
        let v = vault();
        let token = "a".repeat(32);
        v.set_password(SERVER, WORKER, &token, || Ok(())).unwrap();
        for bad in ["x".into(), "x".repeat(513), "!".repeat(32)] {
            assert!(v.set_password(SERVER, WORKER, &bad, || Ok(())).is_err());
        }
        assert!(v
            .set_password(SERVER, WORKER, &"b".repeat(32), || Err("pending".into()))
            .is_err());
        assert!(v.delete_credential(|| Err("unknown".into())).is_err());
        assert_eq!(v.get_password(SERVER, WORKER).unwrap(), token);
    }
}

#[cfg(target_os = "android")]
#[derive(Clone, Copy)]
pub(crate) enum Slot {
    PendingHold,
    PendingInstall,
    NativeStop,
}

#[cfg(target_os = "android")]
impl Slot {
    pub(crate) fn account(self) -> &'static str {
        match self {
            Self::PendingHold => "pending-hold-v1",
            Self::PendingInstall => "pending-install-v1",
            Self::NativeStop => "native-stop-v1",
        }
    }
}

#[cfg(target_os = "android")]
pub(crate) mod journals {
    use super::Slot;
    use crate::android_worker_token_store as native;
    pub(crate) fn read(slot: Slot) -> Result<Option<String>, String> {
        if matches!(slot, Slot::NativeStop) { return Err("Niedozwolony slot".into()); }
        native::journal_read(slot.account())
    }
    pub(crate) fn insert(slot: Slot, raw: &str) -> Result<(), String> {
        if matches!(slot, Slot::NativeStop) { return Err("Niedozwolony slot".into()); }
        native::journal_mutate("journalInsert", slot.account(), raw)
    }
    pub(crate) fn delete_expected(slot: Slot, raw: &str) -> Result<(), String> {
        if matches!(slot, Slot::NativeStop) { return Err("Niedozwolony slot".into()); }
        native::journal_mutate("journalDelete", slot.account(), raw)
    }
    pub(crate) fn stop_read() -> Result<Option<String>, String> {
        native::journal_read("native-stop-v1")
    }
    pub(crate) fn stop_insert(proof: &crate::android_native_stop_outbox::ReportableStop) -> Result<(), String> {
        native::stop_insert(proof)
    }
    pub(crate) fn stop_delete(
        receipt: &crate::android_native_stop_outbox::VerifiedStopReceipt, raw: &str,
    ) -> Result<(), String> {
        native::stop_delete(receipt, raw)
    }

}
