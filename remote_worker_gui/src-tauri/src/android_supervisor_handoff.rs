//! Durable, app-private fence for a handed-off generation. No bearer secret
//! is stored here. A missing job, timeout or lost network response is never
//! termination evidence. Only a bound HTTPS reply about the exact generation
//! can remove the fence. Arena remains the sole owner of lease/checkpoint.
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

const LIMIT: usize = 1024;
const ERROR: &str = "Nierozliczone przekazanie zadania nadzorcy";

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Handoff {
    version: u8,
    origin: String,
    worker_id: String,
    job_id: String,
    lease_sha256: String,
    assignment_sha256: String,
    admission_sha256: String,
}

fn valid_id(id: &str) -> bool {
    (8..=96).contains(&id.len()) && id.bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

impl Handoff {
    pub(crate) fn new(base: &str, worker_id: &str, job_id: &str, lease: &str,
                      assignment: &Value, model: &crate::android_model_source::ApprovedGguf) -> Result<Self, String> {
        if !crate::android_model_cache::valid_digest(lease) { return Err(ERROR.into()); }
        let record = Self {
            version: 1,
            origin: crate::credential_vault::coordinator_url(base)?.origin().ascii_serialization(),
            worker_id: worker_id.into(), job_id: job_id.into(),
            lease_sha256: crate::hexfmt::hex(Sha256::digest(lease.as_bytes())),
            assignment_sha256: {
                let object = assignment.as_object().ok_or(ERROR)?;
                let ordered: std::collections::BTreeMap<_, _> = object.iter().collect();
                crate::hexfmt::hex(Sha256::digest(serde_json::to_vec(&ordered).map_err(|_| ERROR)?))
            },
            admission_sha256: crate::hexfmt::hex(Sha256::digest(serde_json::to_vec(&(
                model.model_id, model.version_id, model.decision_id, &model.sha256,
                model.size_bytes, &model.source_url,
            )).map_err(|_| ERROR)?)),
        };
        record.validate()?;
        Ok(record)
    }

    fn validate(&self) -> Result<(), String> {
        if self.version != 1 || !valid_id(&self.worker_id) || !valid_id(&self.job_id)
            || !crate::android_model_cache::valid_digest(&self.lease_sha256)
            || !crate::android_model_cache::valid_digest(&self.assignment_sha256)
            || !crate::android_model_cache::valid_digest(&self.admission_sha256)
            || crate::credential_vault::coordinator_url(&self.origin)?.origin().ascii_serialization() != self.origin
        { return Err(ERROR.into()); }
        Ok(())
    }

    pub(crate) fn verify_binding(&self, base: &str, worker_id: &str) -> Result<(), String> {
        self.validate()?;
        if self.worker_id != worker_id
            || self.origin != crate::credential_vault::coordinator_url(base)?.origin().ascii_serialization()
        { return Err(ERROR.into()); }
        Ok(())
    }

    pub(crate) fn job_id(&self) -> &str { &self.job_id }
    pub(crate) fn lease_sha256(&self) -> &str { &self.lease_sha256 }
    pub(crate) fn worker_id(&self) -> &str { &self.worker_id }
    pub(crate) fn origin(&self) -> &str { &self.origin }

    fn encode(&self) -> Result<Vec<u8>, String> {
        self.validate()?;
        let raw = serde_json::to_vec(self).map_err(|_| ERROR)?;
        if raw.len() > LIMIT { return Err(ERROR.into()); }
        Ok(raw)
    }

    fn decode(raw: &[u8]) -> Result<Self, String> {
        if raw.len() > LIMIT { return Err(ERROR.into()); }
        let record: Self = serde_json::from_slice(raw).map_err(|_| ERROR)?;
        if record.encode()? != raw { return Err(ERROR.into()); }
        Ok(record)
    }
}

// Constructor private to this module; exact comparison precedes deletion.
pub(crate) struct VerifiedTermination(Handoff);

pub(crate) enum HandoffStatus {
    Pending,
    Registered,
    Terminated(VerifiedTermination),
}

pub(crate) fn verify_status_reply(
    handoff: &Handoff, nonce: &str, reply: &Value,
) -> Result<HandoffStatus, String> {
    handoff.validate()?;
    if nonce.len() != 32 || !nonce.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err(ERROR.into());
    }
    let pending = serde_json::json!({
        "authenticated": true, "source": "coordinator", "nonce": nonce,
        "worker_id": handoff.worker_id(), "job_id": handoff.job_id(),
        "lease_sha256": handoff.lease_sha256(), "state": "handoff_pending",
    });
    if *reply == pending { return Ok(HandoffStatus::Pending); }
    let mut registered = pending.clone();
    registered["state"] = "handoff_registered".into();
    if *reply == registered { return Ok(HandoffStatus::Registered); }
    for event in ["terminated", "completed"] {
        let mut expected = pending.clone();
        expected["state"] = "handoff_terminated".into();
        expected["evidence_event"] = event.into();
        if *reply == expected { return Ok(HandoffStatus::Terminated(VerifiedTermination(handoff.clone()))); }
    }
    Err(ERROR.into())
}

#[cfg(unix)]
mod disk {
    use super::*;
    use std::{fs::{self, File, OpenOptions}, io::{Read, Write}, os::unix::fs::{OpenOptionsExt, PermissionsExt}, path::Path};
    const FILE: &str = "supervisor-handoff-v1.json";

    fn sync_root(root: &Path) -> Result<(), String> {
        File::open(root).and_then(|f| f.sync_all()).map_err(|_| ERROR.into())
    }

    pub(super) fn read(root: &Path) -> Result<Option<Handoff>, String> {
        let path = root.join(FILE);
        // The root is Android's app-private noBackupFilesDir. Reject
        // symlinks/nonregular files before opening and confirm the same inode.
        use std::os::unix::fs::MetadataExt;
        let before = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err(ERROR.into()),
        };
        if !before.is_file() || before.permissions().mode() & 0o077 != 0
            || before.len() == 0 || before.len() > LIMIT as u64 { return Err(ERROR.into()); }
        let mut file = File::open(path).map_err(|_| ERROR)?;
        let meta = file.metadata().map_err(|_| ERROR)?;
        if !meta.is_file() || meta.permissions().mode() & 0o077 != 0
            || meta.dev() != before.dev() || meta.ino() != before.ino()
            || meta.len() == 0 || meta.len() > LIMIT as u64 { return Err(ERROR.into()); }
        let mut raw = Vec::new();
        (&mut file).take((LIMIT + 1) as u64).read_to_end(&mut raw).map_err(|_| ERROR)?;
        Handoff::decode(&raw).map(Some)
    }

    pub(super) fn insert(root: &Path, handoff: &Handoff) -> Result<(), String> {
        let raw = handoff.encode()?;
        // Never replace an unresolved or partially written record. The caller
        // has the local operation and credential permits. No network effect
        // is allowed until both the file and directory are durable.
        let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600)
            .open(root.join(FILE)).map_err(|_| ERROR)?;
        file.write_all(&raw).and_then(|_| file.sync_all()).map_err(|_| ERROR)?;
        sync_root(root)?;
        if read(root)?.as_ref() != Some(handoff) { return Err(ERROR.into()); }
        Ok(())
    }

    pub(super) fn delete(root: &Path, proof: VerifiedTermination) -> Result<(), String> {
        // A crash after unlink is safe: remote death was already verified.
        if read(root)?.as_ref() != Some(&proof.0) { return Err(ERROR.into()); }
        fs::remove_file(root.join(FILE)).map_err(|_| ERROR)?;
        sync_root(root)
    }
}

#[cfg(target_os = "android")]
pub(crate) fn read() -> Result<Option<Handoff>, String> {
    disk::read(&crate::android_worker_token_store::journal_root()?)
}
#[cfg(target_os = "android")]
pub(crate) fn persist(handoff: &Handoff) -> Result<(), String> {
    disk::insert(&crate::android_worker_token_store::journal_root()?, handoff)
}
#[cfg(target_os = "android")]
pub(crate) fn clear(proof: VerifiedTermination) -> Result<(), String> {
    disk::delete(&crate::android_worker_token_store::journal_root()?, proof)
}
#[cfg(target_os = "android")]
pub(crate) fn require_clear() -> Result<(), String> {
    if read()?.is_some() { return Err(ERROR.into()); }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn model() -> crate::android_model_source::ApprovedGguf {
        crate::android_model_source::ApprovedGguf {
            model_id: 1, version_id: 2, decision_id: 3, sha256: "f".repeat(64),
            size_bytes: 4096, source_url: "https://huggingface.co/example/model".into(),
        }
    }
    fn record() -> Handoff {
        Handoff::new("https://arena.example", "worker_1234", "job_123456", &"a".repeat(64),
            &serde_json::json!({"version":4}), &model()).unwrap()
    }
    fn reply(record: &Handoff, nonce: &str, state: &str) -> Value {
        serde_json::json!({
            "authenticated": true, "source": "coordinator", "nonce": nonce,
            "worker_id": record.worker_id(), "job_id": record.job_id(),
            "lease_sha256": record.lease_sha256(), "state": state,
        })
    }

    #[test]
    fn exact_handoff_and_terminal_proof_only() {
        let r = record();
        let nonce = "b".repeat(32);
        assert!(r.verify_binding("https://arena.example/", "worker_1234").is_ok());
        assert!(r.verify_binding("https://evil.example", "worker_1234").is_err());
        assert!(r.verify_binding("https://arena.example", "worker_5678").is_err());
        assert!(!String::from_utf8(r.encode().unwrap()).unwrap().contains(&"a".repeat(64)));
        let pending = reply(&r, &nonce, "handoff_pending");
        assert!(matches!(verify_status_reply(&r, &nonce, &pending).unwrap(), HandoffStatus::Pending));
        assert!(matches!(verify_status_reply(&r, &nonce, &reply(&r, &nonce, "handoff_registered")).unwrap(), HandoffStatus::Registered));
        for state in ["none", "expired", "awaiting_arena", "handoff_terminated"] {
            assert!(verify_status_reply(&r, &nonce, &reply(&r, &nonce, state)).is_err());
        }
        let mut terminal = reply(&r, &nonce, "handoff_terminated");
        terminal["evidence_event"] = "completed".into();
        assert!(matches!(verify_status_reply(&r, &nonce, &terminal).unwrap(), HandoffStatus::Terminated(_)));
        for (field, value) in [("nonce","wrong"),("worker_id","worker_other"),("job_id","job_other"),("lease_sha256","wrong"),("evidence_event","timeout")] {
            let mut bad = terminal.clone();
            bad[field] = value.into();
            assert!(verify_status_reply(&r, &nonce, &bad).is_err());
        }
        terminal["install_allowed"] = true.into();
        assert!(verify_status_reply(&r, &nonce, &terminal).is_err());
    }

    #[test]
    fn retry_binds_exact_workload_and_model_admission() {
        let r = record();
        let other_job = Handoff::new("https://arena.example", "worker_1234", "job_123456", &"a".repeat(64),
            &serde_json::json!({"version":4, "fen":"changed"}), &model()).unwrap();
        assert!(r != other_job);
        let mut changed = model();
        changed.decision_id += 1;
        let other_admission = Handoff::new("https://arena.example", "worker_1234", "job_123456", &"a".repeat(64),
            &serde_json::json!({"version":4}), &changed).unwrap();
        assert!(r != other_admission);
    }

    #[cfg(unix)]
    #[test]
    fn durable_record_refuses_overwrite_corruption_and_wrong_proof() {
        use std::{fs, os::unix::fs::PermissionsExt};
        let root = std::env::temp_dir().join(format!("arena-handoff-test-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }
        let _cleanup = Cleanup(root.clone());
        let r = record();
        assert!(disk::read(&root).unwrap().is_none());
        disk::insert(&root, &r).unwrap();
        assert!(disk::insert(&root, &r).is_err());
        assert!(disk::read(&root).unwrap().as_ref() == Some(&r));
        let other = Handoff::new("https://arena.example", "worker_1234", "job_654321", &"c".repeat(64),
            &serde_json::json!({"version":4}), &model()).unwrap();
        assert!(disk::delete(&root, VerifiedTermination(other)).is_err());
        assert!(disk::read(&root).unwrap().is_some());
        let nonce = "d".repeat(32);
        let mut terminal = reply(&r, &nonce, "handoff_terminated");
        terminal["evidence_event"] = "terminated".into();
        let HandoffStatus::Terminated(proof) = verify_status_reply(&r, &nonce, &terminal).unwrap()
            else { panic!("expected terminal proof"); };
        disk::delete(&root, proof).unwrap();
        assert!(disk::read(&root).unwrap().is_none());
        let path = root.join("supervisor-handoff-v1.json");
        fs::write(&path, b"{").unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        assert!(disk::read(&root).is_err());
        assert!(disk::insert(&root, &r).is_err());
    }
}
