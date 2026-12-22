//! #325: storage-only outbox. Caller must use Android Context.getNoBackupFilesDir()
//! and must observe actual native thread termination before storing. No IPC,
//! transport, checkpoint ACK or permission to install an update is granted here.
#![cfg(unix)]

use std::fs::{self, File};
#[cfg(all(test, not(target_os = "android")))]
use std::fs::OpenOptions;
use std::io;
#[cfg(all(test, not(target_os = "android")))]
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
#[cfg(all(test, not(target_os = "android")))]
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
#[cfg(all(test, not(target_os = "android")))]
use std::sync::atomic::{AtomicU64, Ordering};

const LIMIT: usize = 512;
const PENDING: &str = "pending.v1";
#[cfg(all(test, not(target_os = "android")))]
static SERIAL: AtomicU64 = AtomicU64::new(0);

// Deliberately no Debug or Serialize: lease_token is a bearer secret.
#[derive(PartialEq, Eq)]
pub(crate) struct StopReport {
    coordinator: Option<String>,
    worker_id: String,
    job_id: String,
    request_id: String,
    lease_token: String,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum OutboxError {
    Invalid, Corrupt, Conflict, Storage,
}
type Result<T> = std::result::Result<T, OutboxError>;

fn valid_id(s: &str) -> bool {
    (8..=96).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}
fn hex(s: &str, n: usize) -> bool {
    s.len() == n && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

// Detect accidental corruption only; CRC is NOT authentication.
// Recovery must independently verify the lease at the coordinator (#326).
fn crc32(data: &[u8]) -> u32 {
    let mut c = !0u32;
    for &b in data {
        c ^= u32::from(b);
        for _ in 0..8 { c = (c >> 1) ^ (0xedb88320 & 0u32.wrapping_sub(c & 1)); }
    }
    !c
}

impl StopReport {
    pub(crate) fn new(worker_id: &str, job_id: &str, request_id: &str, lease_token: &str) -> Result<Self> {
        if !valid_id(worker_id) || !valid_id(job_id) || !hex(request_id, 32) || !hex(lease_token, 64) {
            return Err(OutboxError::Invalid);
        }
        Ok(Self { coordinator: None, worker_id: worker_id.into(), job_id: job_id.into(), request_id: request_id.into(), lease_token: lease_token.into() })
    }
    pub(crate) fn bound(base: &str, worker: &str, job: &str, request: &str, lease: &str) -> Result<Self> {
        let origin = crate::android_update_coordinator::stop_recovery_origin(base)
            .map_err(|_| OutboxError::Invalid)?;
        let mut report = Self::new(worker, job, request, lease)?;
        report.coordinator = Some(origin);
        if report.encode().len() > LIMIT { return Err(OutboxError::Invalid); }
        Ok(report)
    }
    pub(crate) fn recovery_identity(&self, base: &str, worker: &str) -> Result<(&str, &str, &str)> {
        let origin = crate::android_update_coordinator::stop_recovery_origin(base)
            .map_err(|_| OutboxError::Invalid)?;
        if self.coordinator.as_deref() != Some(origin.as_str()) || self.worker_id != worker {
            return Err(OutboxError::Conflict);
        }
        Ok((&self.job_id, &self.request_id, &self.lease_token))
    }
    fn encode(&self) -> Vec<u8> {
        let body = if let Some(origin) = &self.coordinator {
            format!("STOP2\n{}\n{}\n{}\n{}\n{}\n", origin, self.worker_id, self.job_id, self.request_id, self.lease_token)
        } else { format!("STOP1\n{}\n{}\n{}\n{}\n", self.worker_id, self.job_id, self.request_id, self.lease_token) };
        format!("{}{:08x}\n", body, crc32(body.as_bytes())).into_bytes()
    }
    fn decode(bytes: &[u8]) -> Result<Self> {
        if bytes.len() > LIMIT { return Err(OutboxError::Corrupt); }
        let s = std::str::from_utf8(bytes).map_err(|_| OutboxError::Corrupt)?;
        let f: Vec<_> = s.split('\n').collect();
        let r = match f.as_slice() {
            ["STOP1", worker, job, request, lease, _, ""] =>
                Self::new(worker, job, request, lease),
            ["STOP2", origin, worker, job, request, lease, _, ""] =>
                Self::bound(origin, worker, job, request, lease),
            _ => Err(OutboxError::Corrupt),
        }.map_err(|_| OutboxError::Corrupt)?;
        if r.encode() != bytes { return Err(OutboxError::Corrupt); }
        Ok(r)
    }
}

/// A validated coordinator receipt, not a STOP/ACK or execution permit.
/// No public fields or deserialization implementation. The transport must
/// supply the authenticated HTTPS response and its locally generated nonce.
pub(crate) struct VerifiedStopReceipt {
    origin: String,
    worker_id: String,
    job_id: String,
    request_id: String,
    lease_sha256: String,
    nonce: String,
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct StopReceiptWire {
    authenticated: bool,
    source: String,
    worker_id: String,
    nonce: String,
    state: String,
    job_id: String,
    request_id: String,
    lease_sha256: String,
    install_allowed: bool,
    dispatch_allowed: bool,
}

impl VerifiedStopReceipt {
    /// Internal validation boundary; never expose this to IPC or accept a
    /// caller-supplied response from WebView. HTTP wiring belongs to #459.
    pub(crate) fn validate(
        origin: &str, worker: &str, nonce: &str, report: &StopReport, body: &[u8],
    ) -> Result<Self> {
        use sha2::{Digest, Sha256};
        let (job, request, lease) = report.recovery_identity(origin, worker)?;
        if !hex(nonce, 32) || body.len() > 4096 { return Err(OutboxError::Invalid); }
        let wire: StopReceiptWire = serde_json::from_slice(body).map_err(|_| OutboxError::Invalid)?;
        let digest = crate::hexfmt::hex(Sha256::digest(lease.as_bytes()));
        if !wire.authenticated || wire.source != "coordinator"
            || wire.state != "stop_report_received" || wire.install_allowed || wire.dispatch_allowed
            || wire.worker_id != worker || wire.job_id != job || wire.request_id != request
            || wire.nonce != nonce || wire.lease_sha256 != digest {
            return Err(OutboxError::Conflict);
        }
        Ok(Self {
            origin: crate::android_update_coordinator::stop_recovery_origin(origin)
                .map_err(|_| OutboxError::Invalid)?,
            worker_id: wire.worker_id, job_id: wire.job_id, request_id: wire.request_id,
            lease_sha256: digest, nonce: wire.nonce,
        })
    }

    // Bind the durable intent to the canonical STOP2 bytes and the validated
    // receipt. Only digests leave the credential store.
    pub(crate) fn deletion_binding(&self, raw: &str) -> Result<String> {
        use sha2::{Digest, Sha256};
        let report = StopReport::decode(raw.as_bytes())?;
        if !self.matches_report(&report) { return Err(OutboxError::Conflict); }
        let report_digest = crate::hexfmt::hex(Sha256::digest(raw.as_bytes()));
        let mut digest = Sha256::new();
        digest.update(b"native-stop-delete-v1");
        for field in [&self.origin, &self.worker_id, &self.job_id,
            &self.request_id, &self.lease_sha256, &self.nonce, &report_digest] {
            digest.update((field.len() as u64).to_be_bytes());
            digest.update(field.as_bytes());
        }
        let binding = format!("{}{}", report_digest, crate::hexfmt::hex(digest.finalize()));
        Ok(format!("{}{}", binding, crate::hexfmt::hex(Sha256::digest(binding.as_bytes()))))
    }

    pub(crate) fn matches_report(&self, report: &StopReport) -> bool {
        use sha2::{Digest, Sha256};
        report.recovery_identity(&self.origin, &self.worker_id).map(|(job, request, lease)| {
            self.job_id == job && self.request_id == request
                && self.lease_sha256 == crate::hexfmt::hex(Sha256::digest(lease.as_bytes()))
        }).unwrap_or(false)
    }
}

#[cfg(all(test, not(target_os = "android")))]
pub(crate) struct StopOutbox { dir: PathBuf }
fn storage(_: io::Error) -> OutboxError { OutboxError::Storage }
fn sync_dir(path: &Path) -> Result<()> { File::open(path).and_then(|f| f.sync_all()).map_err(storage) }
fn private_dir(path: &Path) -> Result<()> {
    let m = fs::symlink_metadata(path).map_err(storage)?;
    if !m.is_dir() || m.permissions().mode() & 0o077 != 0 { return Err(OutboxError::Storage); }
    Ok(())
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum PublishStep { Staged, FileSynced, Published, DirectorySynced, Finished }

struct Stage(PathBuf);
impl Drop for Stage { fn drop(&mut self) { let _ = fs::remove_file(&self.0); } }

#[cfg(all(test, not(target_os = "android")))]
impl StopOutbox {
    /// Caller supplies a trusted app-private, existing no-backup directory.
    pub(crate) fn open(root: &Path) -> Result<Self> {
        // Android owns this root; platform versions may use a shared app
        // group mode. Never chmod the platform directory. Only our dedicated
        // child must be 0700, and neither path may be a symlink.
        if !fs::symlink_metadata(root).map_err(storage)?.is_dir() {
            return Err(OutboxError::Storage);
        }
        let dir = root.join("native-stop-outbox");
        match fs::DirBuilder::new().mode(0o700).create(&dir) {
            Ok(()) => (),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => (),
            Err(e) => return Err(storage(e)),
        }
        private_dir(&dir)?;
        sync_dir(root)?;
        Ok(Self { dir })
    }
    pub(crate) fn load(&self) -> Result<Option<StopReport>> {
        let path = self.dir.join(PENDING);
        let m = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(storage(e)),
        };
        if !m.is_file() || m.permissions().mode() & 0o077 != 0 || m.len() > LIMIT as u64 {
            return Err(OutboxError::Corrupt);
        }
        let mut bytes = Vec::new();
        File::open(path).map_err(storage)?.take((LIMIT + 1) as u64).read_to_end(&mut bytes).map_err(storage)?;
        StopReport::decode(&bytes).map(Some)
    }
    /// fsync staging bytes, atomically publish without replacement, then fsync
    /// directory. Interrupted staging files are never read as STOP evidence.
    pub(crate) fn store(&self, report: &StopReport) -> Result<()> {
        self.store_observed(report, |_| {})
    }

    // Private test observer; production supplies a no-op, not a fault switch.
    fn store_observed(&self, report: &StopReport, mut observe: impl FnMut(PublishStep)) -> Result<()> {
        if let Some(r) = self.load()? {
            return if &r == report { sync_dir(&self.dir) } else { Err(OutboxError::Conflict) };
        }
        let (stage, mut file) = loop {
            let n = SERIAL.fetch_add(1, Ordering::Relaxed);
            let p = self.dir.join(format!(".stage-{}-{}", std::process::id(), n));
            match OpenOptions::new().write(true).create_new(true).mode(0o600).open(&p) {
                Ok(f) => break (Stage(p), f),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(storage(e)),
            }
        };
        file.write_all(&report.encode()).map_err(storage)?;
        observe(PublishStep::Staged);
        file.sync_all().map_err(storage)?;
        observe(PublishStep::FileSynced);
        drop(file);
        match fs::hard_link(&stage.0, self.dir.join(PENDING)) {
            Ok(()) => (),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {
                if self.load()?.as_ref() != Some(report) { return Err(OutboxError::Conflict); }
            }
            Err(e) => return Err(storage(e)),
        }
        observe(PublishStep::Published);
        sync_dir(&self.dir)?;
        observe(PublishStep::DirectorySynced);
        fs::remove_file(&stage.0).map_err(storage)?;
        sync_dir(&self.dir)?;
        observe(PublishStep::Finished);
        Ok(())
    }
}

/// Join and persist in the same blocking task. The caller must retain its
/// generation permit throughout this call, even if the async waiter is dropped.
/// Never invoke persistence for a panic, a failed STOP signal, or an invalid
/// STOP instruction. A failed write cannot produce a successful STOP identity.
#[cfg(test)]
pub(crate) fn complete_joined_stop<T>(
    engine: std::thread::JoinHandle<T>,
    signal: std::result::Result<(), String>,
    stop: std::result::Result<String, String>,
    persist: impl FnOnce(&str) -> Result<()>,
) -> std::result::Result<String, String> {
    complete_joined_stop_observed(engine, signal, stop, || {}, persist)
}

pub(crate) fn complete_joined_stop_observed<T>(
    engine: std::thread::JoinHandle<T>,
    signal: std::result::Result<(), String>,
    stop: std::result::Result<String, String>,
    observe_join: impl FnOnce(),
    persist: impl FnOnce(&str) -> Result<()>,
) -> std::result::Result<String, String> {
    let joined = engine.join();
    observe_join();
    joined.map_err(|_| "Błąd wątku llama.cpp".to_owned())?;
    signal?;
    let request_id = stop?;
    persist(&request_id).map_err(|_| "Nie zapisano trwałego raportu STOP".to_owned())?;
    Ok(request_id)
}

// Keep the native quiescence test on the durable write path itself.
pub(crate) fn persist_only_if_quiesced(
    confirm: impl FnOnce() -> std::result::Result<(), String>,
    persist: impl FnOnce() -> std::result::Result<(), String>,
) -> std::result::Result<(), String> {
    confirm()?;
    persist()
}

// Private constructor: only a local join or verified supervisor proof may authorize the report.
#[cfg(target_os = "android")]
pub(crate) struct ReportableStop(StopReport);
#[cfg(target_os = "android")]
impl ReportableStop {
    pub(crate) fn encoded(&self) -> Vec<u8> { self.0.encode() }
}

#[cfg(target_os = "android")]
pub(crate) struct StopOutbox;

#[cfg(target_os = "android")]
impl StopOutbox {
    pub(crate) fn load(&self) -> Result<Option<StopReport>> {
        crate::credential_journal::native_stop_read()
            .map_err(|_| OutboxError::Storage)?
            .map(|raw| StopReport::decode(raw.as_bytes())).transpose()
    }


    fn delete_received(&self, report: &StopReport, receipt: &VerifiedStopReceipt) -> Result<()> {
        let bytes = report.encode();
        let raw = std::str::from_utf8(&bytes).map_err(|_| OutboxError::Invalid)?;
        crate::credential_journal::native_stop_delete(raw, receipt)
    }

    /// Deliver the persisted report while holding the same permit as dispatch.
    /// True means the caller must finish this invocation after delivery.
    pub(crate) async fn drain_pending(
        &self, _permit: &crate::android_local_llama::LocalGenerationPermit,
        base: &str, worker: &str, token: &str,
    ) -> std::result::Result<bool, String> {
        let Some(report) = self.load().map_err(|_| "Dziennik STOP niedostępny")? else {
            return Ok(false);
        };
        let receipt = crate::android_update_coordinator::receive_stop_with_retry(base, worker, token, &report)
            .await.map_err(|_| "Nie potwierdzono trwałego odbioru STOP")?;
        self.delete_received(&report, &receipt).map_err(|_| "Nie opróżniono dziennika STOP")?;
        Ok(true)
    }

    pub(crate) fn persist_supervised_stop(
        &self, _permit: &crate::android_local_llama::LocalGenerationPermit,
        proof: crate::android_update_coordinator::VerifiedSupervisedStop,
    ) -> std::result::Result<(), String> {
        crate::credential_journal::native_stop_insert(&ReportableStop(proof.into_report()))
            .map_err(|_| "Nie zapisano trwałego raportu nadzorowanego STOP".into())
    }

    // Keep join and durable persistence in one blocking operation. The caller
    // must retain its generation permit, and validate STOP identity beforehand.
    pub(crate) fn persist_after_join<T>(
        _permit: &mut crate::android_local_llama::LocalGenerationPermit,
        control: &crate::android_llama_runtime::EngineControl,
        engine: std::thread::JoinHandle<T>,
        signal: std::result::Result<(), String>,
        stop: std::result::Result<String, String>,
        started: std::time::Instant,
        observations: &crate::android_model_lifecycle::OwnerObservations,
        base: &str, worker_id: &str, job_id: &str, lease_token: &str,
    ) -> std::result::Result<String, String> {
        complete_joined_stop_observed(engine, signal, stop, || observations.cancelled_and_joined(started), |request_id| {
            Self::persist_quiesced_stop(control, base, worker_id, job_id, request_id, lease_token)
                .map_err(|_| OutboxError::Storage)
        })
    }

    // A late STOP may only use this entry after an actual successful join.
    pub(crate) fn persist_after_finished(
        _permit: &mut crate::android_local_llama::LocalGenerationPermit,
        _joined: &crate::android_native_executor::JoinedOwner,
        control: &crate::android_llama_runtime::EngineControl,
        base: &str, worker_id: &str, job_id: &str, request_id: &str, lease_token: &str,
    ) -> std::result::Result<(), String> {
        Self::persist_quiesced_stop(control, base, worker_id, job_id, request_id, lease_token)
    }

    /// #869: STOP of a nord v5 move. The engine process is killed and reaped
    /// (`quiesced`) after the owner thread has joined; only then is the report
    /// written. Same durable report and delivery as v4.
    pub(crate) fn persist_after_nord_join<T>(
        _permit: &mut crate::android_local_llama::LocalGenerationPermit,
        engine: std::thread::JoinHandle<T>,
        signal: std::result::Result<(), String>,
        stop: std::result::Result<String, String>,
        quiesced: impl FnOnce() -> std::result::Result<(), String>,
        base: &str, worker_id: &str, job_id: &str, lease_token: &str,
    ) -> std::result::Result<String, String> {
        complete_joined_stop_observed(engine, signal, stop, || {}, |request_id| {
            persist_only_if_quiesced(quiesced, || {
                let report = StopReport::bound(base, worker_id, job_id, request_id, lease_token)
                    .map_err(|_| "Nieprawidłowy raport STOP")?;
                crate::credential_journal::native_stop_insert(&ReportableStop(report))
                    .map_err(|_| "Nie zapisano trwałego raportu STOP".into())
            }).map_err(|_| OutboxError::Storage)
        })
    }

    /// #869: a STOP seen after a finished nord move. The caller has already
    /// joined the owner and killed and reaped the engine (`quiesced`).
    pub(crate) fn persist_after_nord_finished(
        _permit: &mut crate::android_local_llama::LocalGenerationPermit,
        quiesced: impl FnOnce() -> std::result::Result<(), String>,
        base: &str, worker_id: &str, job_id: &str, request_id: &str, lease_token: &str,
    ) -> std::result::Result<(), String> {
        persist_only_if_quiesced(quiesced, || {
            let report = StopReport::bound(base, worker_id, job_id, request_id, lease_token)
                .map_err(|_| "Nieprawidłowy raport STOP")?;
            crate::credential_journal::native_stop_insert(&ReportableStop(report))
                .map_err(|_| "Nie zapisano trwałego raportu STOP".into())
        })
    }

    // Both entry points prove join before this private constructor can
    // reach CredentialVault. A bridge error must not mint STOP evidence.
    fn persist_quiesced_stop(
        control: &crate::android_llama_runtime::EngineControl,
        base: &str, worker_id: &str, job_id: &str, request_id: &str, lease_token: &str,
    ) -> std::result::Result<(), String> {
        persist_only_if_quiesced(|| control.confirm_quiescence(), || {
            let report = StopReport::bound(base, worker_id, job_id, request_id, lease_token)
                .map_err(|_| "Nieprawidłowy raport STOP")?;
            crate::credential_journal::native_stop_insert(&ReportableStop(report))
                .map_err(|_| "Nie zapisano trwałego raportu STOP".into())
        })
    }
}

#[cfg(all(test, not(target_os = "android")))]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    struct Temp(PathBuf);
    impl Temp {
        fn new() -> Self {
            let p = std::env::temp_dir().join(format!("stop-outbox-{}-{}", std::process::id(), SERIAL.fetch_add(1, Ordering::Relaxed)));
            fs::DirBuilder::new().mode(0o700).create(&p).unwrap();
            Self(p)
        }
    }
    impl Drop for Temp { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }
    fn report() -> StopReport { StopReport::new("worker_1234", "job_12345678", &"a".repeat(32), &"b".repeat(64)).unwrap() }
    fn other() -> StopReport { StopReport::new("worker_1234", "job_87654321", &"a".repeat(32), &"b".repeat(64)).unwrap() }

    #[test]
    fn unavailable_coordinator_keeps_persisted_stop_and_blocks_dispatch() {
        let t = Temp::new();
        let q = StopOutbox::open(&t.0).unwrap();
        let r = StopReport::bound("https://127.0.0.1", "worker_1234", "job_12345678",
                                  &"a".repeat(32), &"b".repeat(64)).unwrap();
        q.store(&r).unwrap();
        let before = fs::read(q.dir.join(PENDING)).unwrap();
        // Reopen storage to simulate recovery after restart.
        let loaded = StopOutbox::open(&t.0).unwrap().load().unwrap();
        let result = tauri::async_runtime::block_on(
            crate::android_update_coordinator::pending_stop_dispatch_gate(
                loaded, crate::android_update_coordinator::test_unavailable_stop_transport));
        assert_eq!(result, Err("Koordynator STOP niedostępny".into()));
        assert!(q.load().unwrap().as_ref() == Some(&r));
        assert_eq!(fs::read(q.dir.join(PENDING)).unwrap(), before);
    }

    #[test]
    fn bound_report_roundtrip_and_legacy_block() {
        let t = Temp::new();
        let q = StopOutbox::open(&t.0).unwrap();
        let r = StopReport::bound("https://arena.example/", "worker_1234", "job_12345678",
                                  &"a".repeat(32), &"b".repeat(64)).unwrap();
        q.store(&r).unwrap();
        let loaded = StopOutbox::open(&t.0).unwrap().load().unwrap().unwrap();
        assert!(loaded == r);
        assert!(loaded.recovery_identity("https://ARENA.example", "worker_1234").is_ok());
        assert!(loaded.recovery_identity("https://other.example", "worker_1234").is_err());
        assert!(loaded.recovery_identity("https://arena.example", "worker_other").is_err());
        assert!(report().recovery_identity("https://arena.example", "worker_1234").is_err());
        assert!(StopReport::bound("http://arena.example", "worker_1234", "job_12345678",
                                  &"a".repeat(32), &"b".repeat(64)).is_err());
    }

    #[test]
    fn roundtrip_and_repeat() {
        let t = Temp::new(); let r = report(); let q = StopOutbox::open(&t.0).unwrap();
        assert!(q.load().unwrap().is_none());
        q.store(&r).unwrap(); q.store(&r).unwrap();
        let q = StopOutbox::open(&t.0).unwrap();
        assert!(q.load().unwrap().as_ref() == Some(&r));
        assert_eq!(fs::metadata(q.dir.join(PENDING)).unwrap().permissions().mode() & 0o777, 0o600);
    }
    #[test]
    fn conflict_preserves_first() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap(); let r = report();
        q.store(&r).unwrap();
        assert_eq!(q.store(&other()), Err(OutboxError::Conflict));
        assert!(q.load().unwrap().as_ref() == Some(&r));
    }
    #[test]
    fn invalid_truncated_oversize_and_changed_bytes() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap(); let r = report();
        q.store(&r).unwrap();
        let p = q.dir.join(PENDING);
        let mut changed = r.encode(); changed[7] = b'x';
        for bytes in [b"STOP1\n".to_vec(), changed, vec![b'x'; LIMIT+1]] {
            fs::write(&p, bytes).unwrap();
            assert!(matches!(q.load(), Err(OutboxError::Corrupt)));
            assert_eq!(q.store(&r), Err(OutboxError::Corrupt));
        }
    }
    #[test]
    fn interrupted_staging_not_visible() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap();
        OpenOptions::new().write(true).create_new(true).mode(0o600).open(q.dir.join(".stage-interrupted")).unwrap().write_all(b"partial").unwrap();
        assert!(StopOutbox::open(&t.0).unwrap().load().unwrap().is_none());
        q.store(&report()).unwrap();
        assert!(q.load().unwrap().is_some());
    }
    #[test]
    fn symlink_and_insecure_mode_rejected() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap(); let p = q.dir.join(PENDING);
        symlink(t.0.join("missing"), &p).unwrap();
        assert!(matches!(q.load(), Err(OutboxError::Corrupt)));
        fs::remove_file(&p).unwrap(); q.store(&report()).unwrap();
        fs::set_permissions(&p, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(matches!(q.load(), Err(OutboxError::Corrupt)));
    }
    #[test]
    fn concurrent_writers_no_replace() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap(); let r = report(); let o = other();
        let (a,b) = std::thread::scope(|s| {
            let a = s.spawn(|| q.store(&r)); let b = s.spawn(|| q.store(&o));
            (a.join().unwrap(), b.join().unwrap())
        });
        assert!((a == Ok(()) && b == Err(OutboxError::Conflict)) || (b == Ok(()) && a == Err(OutboxError::Conflict)));
        assert!(q.load().unwrap().as_ref() == Some(if a.is_ok() { &r } else { &o }));
    }
    #[test]
    fn joined_stop_persists_only_after_thread_exit() {
        use std::sync::{Arc, atomic::AtomicBool};
        struct Exited(Arc<AtomicBool>);
        impl Drop for Exited {
            fn drop(&mut self) { self.0.store(true, Ordering::Release); }
        }
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap();
        let exited = Arc::new(AtomicBool::new(false));
        let thread_flag = Arc::clone(&exited);
        let engine = std::thread::spawn(move || {
            let _exited = Exited(thread_flag);
        });
        let id = "a".repeat(32);
        let result = complete_joined_stop(engine, Ok(()), Ok(id.clone()), |request| {
            assert!(exited.load(Ordering::Acquire));
            q.store(&StopReport::new("worker_1234", "job_12345678", request, &"b".repeat(64))?)
        }).unwrap();
        assert_eq!(result, id);
        assert!(q.load().unwrap().as_ref() == Some(&report()));
    }

    #[test]
    fn failed_join_signal_or_instruction_never_persists() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap();
        for (panic, signal_ok, stop_ok) in [(true,true,true), (false,false,true), (false,true,false)] {
            let engine = std::thread::spawn(move || { if panic { panic!("test"); } });
            let signal = if signal_ok { Ok(()) } else { Err("signal".into()) };
            let stop = if stop_ok { Ok("a".repeat(32)) } else { Err("instruction".into()) };
            assert!(complete_joined_stop(engine, signal, stop, |_| {
                panic!("persistence must not run")
            }).is_err());
            assert!(q.load().unwrap().is_none());
        }
    }

    #[test]
    fn write_failure_or_conflict_cannot_return_successful_stop() {
        let t = Temp::new(); let q = StopOutbox::open(&t.0).unwrap();
        q.store(&other()).unwrap();
        let result = complete_joined_stop(std::thread::spawn(|| ()), Ok(()), Ok("a".repeat(32)), |_| q.store(&report()));
        assert_eq!(result, Err("Nie zapisano trwałego raportu STOP".into()));
        assert!(q.load().unwrap().as_ref() == Some(&other()));
        let result = complete_joined_stop(std::thread::spawn(|| ()), Ok(()), Ok("a".repeat(32)), |_| Err(OutboxError::Storage));
        assert!(result.is_err());
    }

    #[test]
    fn crash_child() {
        let Some(root) = std::env::var_os("ARENA_OUTBOX_TEST_CHILD_ROOT") else { return; };
        let step = match std::env::var("ARENA_OUTBOX_TEST_CHILD_STEP").unwrap().as_str() {
            "staged" => PublishStep::Staged,
            "file_synced" => PublishStep::FileSynced,
            "published" => PublishStep::Published,
            "directory_synced" => PublishStep::DirectorySynced,
            "finished" => PublishStep::Finished,
            _ => panic!("unknown test step"),
        };
        let q = StopOutbox::open(Path::new(&root)).unwrap();
        q.store_observed(&report(), |current| {
            if current == step {
                println!("OUTBOX_TEST_BOUNDARY");
                std::io::stdout().flush().unwrap();
                loop { std::thread::park(); }
            }
        }).unwrap();
        panic!("expected storage boundary not reached");
    }

    fn kill_at_boundary(root: &Path, step: &str) {
        use std::io::{BufRead, BufReader};
        use std::os::unix::process::ExitStatusExt;
        use std::process::{Child, Command, Stdio};
        use std::sync::mpsc;
        use std::time::Duration;
        struct ChildGuard(Child);
        impl Drop for ChildGuard {
            fn drop(&mut self) {
                let _ = self.0.kill();
                let _ = self.0.wait();
            }
        }
        let module = module_path!().split_once("::").unwrap().1;
        let name = format!("{module}::crash_child");
        let mut child = ChildGuard(Command::new(std::env::current_exe().unwrap())
            .args(["--exact", &name, "--nocapture"])
            .env("ARENA_OUTBOX_TEST_CHILD_ROOT", root)
            .env("ARENA_OUTBOX_TEST_CHILD_STEP", step)
            .stdout(Stdio::piped()).stderr(Stdio::null())
            .spawn().unwrap());
        let stdout = child.0.stdout.take().unwrap();
        let (tx, rx) = mpsc::channel();
        let reader = std::thread::spawn(move || {
            let reached = BufReader::new(stdout).lines()
                .map_while(std::result::Result::ok)
                .any(|line| line.trim() == "OUTBOX_TEST_BOUNDARY");
            let _ = tx.send(reached);
        });
        let reached = rx.recv_timeout(Duration::from_secs(10));
        child.0.kill().unwrap();
        let status = child.0.wait().unwrap();
        reader.join().unwrap();
        assert_eq!(status.signal(), Some(9));
        assert_eq!(reached.unwrap(), true);
    }

    #[test]
    fn abrupt_process_death_at_real_storage_boundaries() {
        for (step, visible) in [
            ("staged", false), ("file_synced", false),
            ("published", true), ("directory_synced", true), ("finished", true),
        ] {
            let t = Temp::new();
            kill_at_boundary(&t.0, step);
            let q = StopOutbox::open(&t.0).unwrap();
            let found = q.load().unwrap();
            if visible {
                assert!(found.as_ref() == Some(&report()), "{step}");
                assert_eq!(q.store(&other()), Err(OutboxError::Conflict), "{step}");
            } else {
                assert!(found.is_none(), "{step}");
            }
            // Storage retry only: #326 must independently verify authoritative STOP.
            q.store(&report()).unwrap();
            assert!(q.load().unwrap().as_ref() == Some(&report()), "{step}");
        }
    }

    #[test]
    fn strict_schema_and_crc_vector() {
        assert_eq!(crc32(b"123456789"), 0xcbf43926);
        assert!(matches!(StopReport::new("worker\n1234", "job_12345678", &"a".repeat(32), &"b".repeat(64)), Err(OutboxError::Invalid)));
        assert!(matches!(StopReport::new("worker_1234", "job_12345678", &"A".repeat(32), &"b".repeat(64)), Err(OutboxError::Invalid)));
    }
}

#[cfg(test)]
pub(crate) fn test_decode_stop(raw: &str) -> StopReport {
    StopReport::decode(raw.as_bytes()).unwrap()
}

#[cfg(test)]
pub(crate) fn test_verified_stop(request_char: &str, nonce_char: &str) -> (String, VerifiedStopReceipt) {
    use sha2::{Digest, Sha256};
    let origin = "https://arena.example";
    let worker = "worker_1234";
    let job = "job_12345678";
    let request = request_char.repeat(32);
    let nonce = nonce_char.repeat(32);
    let lease = "b".repeat(64);
    let report = StopReport::bound(origin, worker, job, &request, &lease).unwrap();
    let body = serde_json::json!({
        "authenticated": true, "source": "coordinator", "worker_id": worker,
        "job_id": job, "request_id": request, "nonce": nonce,
        "lease_sha256": crate::hexfmt::hex(Sha256::digest(lease.as_bytes())),
        "state": "stop_report_received", "install_allowed": false, "dispatch_allowed": false
    });
    let receipt = VerifiedStopReceipt::validate(origin, worker, &nonce, &report,
        &serde_json::to_vec(&body).unwrap()).unwrap();
    (String::from_utf8(report.encode()).unwrap(), receipt)
}

#[cfg(test)]
mod receipt_tests {
    use super::*;
    use serde_json::{json, Value};
    use sha2::{Digest, Sha256};
    const ORIGIN: &str = "https://arena.example";
    const WORKER: &str = "worker_1234";
    const NONCE: &str = "0123456789abcdef0123456789abcdef";
    fn report() -> StopReport {
        StopReport::bound(ORIGIN, WORKER, "job_12345678", &"a".repeat(32), &"b".repeat(64)).unwrap()
    }
    fn reply() -> Value {
        json!({"authenticated":true,"source":"coordinator","worker_id":WORKER,
            "nonce":NONCE,"state":"stop_report_received","job_id":"job_12345678",
            "request_id":"a".repeat(32),"lease_sha256":crate::hexfmt::hex(Sha256::digest("b".repeat(64).as_bytes())),
            "install_allowed":false,"dispatch_allowed":false})
    }
    fn validate(value: &Value) -> Result<VerifiedStopReceipt> {
        VerifiedStopReceipt::validate(ORIGIN, WORKER, NONCE, &report(), &serde_json::to_vec(value).unwrap())
    }
    #[test]
    fn exact_receipt_matches_only_bound_report() {
        let receipt = validate(&reply()).unwrap();
        assert!(receipt.matches_report(&report()));
        for (origin, worker, job, request, lease) in [
            ("https://other.example", WORKER, "job_12345678", "a", "b"),
            (ORIGIN, "worker_5678", "job_12345678", "a", "b"),
            (ORIGIN, WORKER, "job_87654321", "a", "b"),
            (ORIGIN, WORKER, "job_12345678", "c", "b"),
            (ORIGIN, WORKER, "job_12345678", "a", "c"),
        ] {
            assert!(!receipt.matches_report(&StopReport::bound(origin,worker,job,&request.repeat(32),&lease.repeat(64)).unwrap()));
        }
        let legacy = StopReport::new(WORKER,"job_12345678",&"a".repeat(32),&"b".repeat(64)).unwrap();
        assert!(!receipt.matches_report(&legacy));
        assert!(VerifiedStopReceipt::validate(ORIGIN,WORKER,NONCE,&legacy,&serde_json::to_vec(&reply()).unwrap()).is_err());
    }
    #[test]
    fn rejects_every_missing_or_wrong_field_and_unknown_field() {
        let original = reply();
        for key in original.as_object().unwrap().keys() {
            let mut missing = original.clone();
            missing.as_object_mut().unwrap().remove(key);
            assert!(validate(&missing).is_err(), "missing {key}");
            let mut wrong = original.clone();
            wrong[key] = json!(null);
            assert!(validate(&wrong).is_err(), "wrong type {key}");
        }
        for (key, value) in [
            ("authenticated",json!(false)),("source",json!("worker")),("worker_id",json!("worker_5678")),
            ("nonce",json!("f".repeat(32))),("state",json!("stop_recovery_validated")),
            ("job_id",json!("job_87654321")),("request_id",json!("c".repeat(32))),
            ("lease_sha256",json!("b".repeat(64))),("install_allowed",json!(true)),("dispatch_allowed",json!(true)),
            ("extra",json!(false)),
        ] {
            let mut wrong = original.clone(); wrong[key] = value;
            assert!(validate(&wrong).is_err(), "wrong {key}");
        }
    }
    #[test]
    fn rejects_duplicate_fields_bad_nonce_origin_and_oversize() {
        let bytes = serde_json::to_vec(&reply()).unwrap();
        for (origin, nonce) in [("https://other.example",NONCE),(ORIGIN,"bad"),("http://arena.example",NONCE)] {
            assert!(VerifiedStopReceipt::validate(origin,WORKER,nonce,&report(),&bytes).is_err());
        }
        let duplicate = format!("{{\"authenticated\":true,{}", &serde_json::to_string(&reply()).unwrap()[1..]);
        assert!(VerifiedStopReceipt::validate(ORIGIN,WORKER,NONCE,&report(),duplicate.as_bytes()).is_err());
        assert!(VerifiedStopReceipt::validate(ORIGIN,WORKER,NONCE,&report(),&vec![b' ';4097]).is_err());
    }
}

#[cfg(test)]
#[test]
fn stop_observation_follows_join_and_precedes_persistence() {
    use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
    let done = Arc::new(AtomicBool::new(false));
    let owner_done = done.clone();
    let owner = std::thread::spawn(move || owner_done.store(true, Ordering::Release));
    let observed = AtomicBool::new(false);
    let result = complete_joined_stop_observed(owner, Ok(()), Ok("a".repeat(32)),
        || {
            assert!(done.load(Ordering::Acquire));
            observed.store(true, Ordering::Release);
        },
        |_| {
            assert!(observed.load(Ordering::Acquire));
            Ok(())
        });
    assert!(result.is_ok());
}
