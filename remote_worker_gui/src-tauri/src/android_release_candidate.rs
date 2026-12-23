//! Native V1 validation and operation binding for Android updates.
use crate::android_update_identity::{WORKER_PACKAGE_ID, WORKER_SIGNING_CERT_SHA256};
use crate::WorkerReleaseChannel;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::HashSet;

const REPOSITORY: &str = "MarVinPL/ai-chess-arena";
const MAX_VERSION_CODE: u64 = 999_999_999;
const MAX_APK_BYTES: u64 = 200 * 1024 * 1024;
const MAX_AGE_SECONDS: u64 = 1800;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CandidateFeed {
    schema_version: u32,
    state: String,
    verified_at: Option<u64>,
    expires_at: Option<u64>,
    candidates: Vec<ReleaseCandidate>,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ReleaseCandidate {
    schema_version: u32,
    state: String,
    repository: String,
    pub(crate) release_operation_id: String,
    pub(crate) version_code: u64,
    version_name: String,
    source_pr: u64,
    sequence: u32,
    channel: String,
    pub(crate) release_tag: String,
    release_id: u64,
    asset_id: u64,
    asset_name: String,
    asset_size: u64,
    signed_apk_sha256: String,
    unsigned_apk_sha256: String,
    certificate_sha256: String,
    package_id: String,
    abi: String,
    source_sha: String,
    workflow_sha: String,
    build_fingerprint: String,
    provenance_sha256: String,
    provenance_asset_id: u64,
    checksum_asset_id: u64,
    checksum_sha256: String,
    checksum_size: u64,
    provenance_size: u64,
    run_id: u64,
    run_attempt: u64,
    job_id: u64,
    artifact_id: u64,
}

fn lowercase_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn canonical_version(value: &str) -> bool {
    let mut parts = value.split('.');
    (0..3).all(|_| {
        parts.next().is_some_and(|part| {
            !part.is_empty()
                && part.len() <= 3
                && (part.len() == 1 || !part.starts_with('0'))
                && part.bytes().all(|b| b.is_ascii_digit())
        })
    }) && parts.next().is_none()
}

impl ReleaseCandidate {
    pub(crate) fn channel(&self) -> Result<WorkerReleaseChannel, &'static str> {
        match self.channel.as_str() {
            "Latest" => Ok(WorkerReleaseChannel::Latest),
            "Pre-release" => Ok(WorkerReleaseChannel::PreRelease),
            _ => Err("Nierozpoznany kanał wydania"),
        }
    }

    fn operation_id(&self) -> String {
        // Keys follow the producer's sorted compact JSON order, including
        // inside request. PR number and sequence are decimal strings.
        let operation = serde_json::json!({
            "repository": REPOSITORY,
            "request": {
                "channel": self.channel,
                "pr": self.source_pr.to_string(),
                "release_tag": self.release_tag,
                "sequence": self.sequence.to_string(),
                "source_sha": self.source_sha,
                "version": self.version_name,
                "workflow_sha": self.workflow_sha,
            },
            "version_code": self.version_code,
        });
        crate::hexfmt::hex(Sha256::digest(operation.to_string().as_bytes()))
    }

    fn validate(&self) -> Result<WorkerReleaseChannel, &'static str> {
        if self.schema_version != 1
            || self.state != "PUBLISHED"
            || self.repository != REPOSITORY
            || self.certificate_sha256 != WORKER_SIGNING_CERT_SHA256
            || self.package_id != WORKER_PACKAGE_ID
            || self.abi != "arm64-v8a"
            || !(1..=MAX_VERSION_CODE).contains(&self.version_code)
            || !(1..=MAX_VERSION_CODE).contains(&self.source_pr)
            || !(1..=999_999).contains(&self.sequence)
            || !canonical_version(&self.version_name)
            || ![&self.source_sha, &self.workflow_sha]
                .iter()
                .all(|value| lowercase_hex(value, 40))
            || ![
                &self.release_operation_id,
                &self.signed_apk_sha256,
                &self.unsigned_apk_sha256,
                &self.build_fingerprint,
                &self.provenance_sha256,
                &self.checksum_sha256,
            ]
            .iter()
            .all(|value| lowercase_hex(value, 64))
            || [
                self.release_id,
                self.asset_id,
                self.provenance_asset_id,
                self.checksum_asset_id,
                self.asset_size,
                self.checksum_size,
                self.provenance_size,
                self.run_id,
                self.run_attempt,
                self.job_id,
                self.artifact_id,
            ]
            .contains(&0)
            || self.asset_size >= MAX_APK_BYTES
        {
            return Err("Nieprawidłowe metadane wydania Workera");
        }

        let channel = self.channel()?;
        let version = &self.version_name;
        // The APK name must follow the same family as the tag (#981).
        let (prefix, _) = crate::android_update_asset::split_android_tag(&self.release_tag)
            .ok_or("Niezgodna tożsamość wydania Workera")?;
        let (tag, asset) = match channel {
            WorkerReleaseChannel::Latest if self.source_sha == self.workflow_sha => (
                format!("{prefix}{version}"),
                format!("ai-chess-arena-{prefix}{version}-arm64.apk"),
            ),
            WorkerReleaseChannel::PreRelease => (
                format!("{prefix}{version}-test.{}", self.sequence),
                format!(
                    "ai-chess-arena-{prefix}{version}-test{}-arm64.apk",
                    self.sequence
                ),
            ),
            WorkerReleaseChannel::Latest => return Err("Niezgodne źródło wydania Latest"),
        };
        if self.release_tag != tag
            || self.asset_name != asset
            || self.release_operation_id != self.operation_id()
        {
            return Err("Niezgodna tożsamość wydania Workera");
        }
        Ok(channel)
    }
}

#[cfg(target_os = "android")]
impl ReleaseCandidate {
    pub(crate) fn apk(&self) -> crate::android_update_asset::ApkCandidate {
        crate::android_update_asset::ApkCandidate {
            name: self.asset_name.clone(),
            download_url: format!(
                "https://api.github.com/repos/{REPOSITORY}/releases/assets/{}",
                self.asset_id
            ),
            size: self.asset_size,
            expected_sha256: self.signed_apk_sha256.clone(),
        }
    }

    /// Copy on the Arena server (#917), used only when GitHub fails. The same
    /// size, SHA-256, package and signer are required from either source.
    pub(crate) fn mirror_url(&self) -> String {
        format!("{}{}/{}", crate::android_update_download::MIRROR_PREFIX, self.release_tag, self.asset_name)
    }

    pub(crate) fn release_id(&self) -> u64 {
        self.release_id
    }

    pub(crate) fn size_bytes(&self) -> u64 {
        self.asset_size
    }
}

#[derive(Default)]
pub(crate) struct ReleaseSelection {
    active_id: Option<String>,
    candidate: Option<ReleaseCandidate>,
}

impl ReleaseSelection {
    pub(crate) fn begin(&mut self, id: String) {
        self.active_id = Some(id);
        self.candidate = None;
    }

    pub(crate) fn finish(
        &mut self,
        id: &str,
        candidate: Option<ReleaseCandidate>,
    ) -> Result<(), &'static str> {
        if self.active_id.as_deref() != Some(id) {
            return Err("Sprawdzenie wydania zostało zastąpione");
        }
        self.candidate = candidate;
        Ok(())
    }

    pub(crate) fn require(&self, id: &str) -> Result<&ReleaseCandidate, &'static str> {
        if self.active_id.as_deref() == Some(id) {
            if let Some(candidate) = &self.candidate {
                return Ok(candidate);
            }
        }
        Err("Sprawdź ponownie wybrany kanał aktualizacji")
    }

    pub(crate) fn invalidate(&mut self, id: &str) {
        if self.active_id.as_deref() == Some(id) {
            *self = Self::default();
        }
    }
}

impl CandidateFeed {
    #[cfg(target_os = "android")]
    pub(crate) fn expires_at(&self) -> Option<u64> {
        self.expires_at
    }

    /// Validate the complete snapshot before returning a candidate.
    pub(crate) fn select(
        &self,
        channel: WorkerReleaseChannel,
        now: u64,
    ) -> Result<Option<&ReleaseCandidate>, &'static str> {
        let (Some(verified_at), Some(expires_at)) = (self.verified_at, self.expires_at) else {
            return Err("Brak aktualnych dowodów wydania Workera");
        };
        if self.schema_version != 1
            || self.state != "verified"
            || verified_at == 0
            || now < verified_at
            || now >= expires_at
            || expires_at.checked_sub(verified_at) != Some(MAX_AGE_SECONDS)
        {
            return Err("Brak aktualnych dowodów wydania Workera");
        }
        let mut previous_code = 0;
        let mut release_tags = HashSet::new();
        let mut release_ids = HashSet::new();
        let mut asset_ids = HashSet::new();
        let mut newest = None;
        for candidate in &self.candidates {
            let candidate_channel = candidate.validate()?;
            if candidate.version_code <= previous_code
                || !release_tags.insert(&candidate.release_tag)
                || !release_ids.insert(candidate.release_id)
                || ![
                    candidate.asset_id,
                    candidate.provenance_asset_id,
                    candidate.checksum_asset_id,
                ]
                .into_iter()
                .all(|asset_id| asset_ids.insert(asset_id))
            {
                return Err("Niejednoznaczna lista wydań Workera");
            }
            previous_code = candidate.version_code;
            if candidate_channel == channel {
                newest = Some(candidate);
            }
        }
        Ok(newest)
    }
}

pub(crate) fn is_upgrade(candidate: &ReleaseCandidate, installed_code: u64) -> bool {
    installed_code > 0 && candidate.version_code > installed_code
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    fn row(code: u64, channel: &str, sequence: u32) -> Value {
        let version = "0.1.5";
        let (tag, asset) = if channel == "Latest" {
            (
                format!("worker-v{version}"),
                format!("ai-chess-arena-worker-v{version}-arm64.apk"),
            )
        } else {
            (
                format!("worker-v{version}-test.{sequence}"),
                format!("ai-chess-arena-worker-v{version}-test{sequence}-arm64.apk"),
            )
        };
        let mut row = json!({
            "schema_version": 1, "state": "PUBLISHED", "repository": REPOSITORY,
            "release_operation_id": "0".repeat(64), "version_code": code, "version_name": version,
            "source_pr": 518, "sequence": sequence, "channel": channel, "release_tag": tag,
            "release_id": code + 100, "asset_id": code * 10, "asset_name": asset,
            "asset_size": 1024, "signed_apk_sha256": "1".repeat(64),
            "unsigned_apk_sha256": "2".repeat(64), "certificate_sha256": WORKER_SIGNING_CERT_SHA256,
            "package_id": WORKER_PACKAGE_ID, "abi": "arm64-v8a",
            "source_sha": "0b2a2318f4cae01b0161c311aeacea8135cfcb77",
            "workflow_sha": "0b2a2318f4cae01b0161c311aeacea8135cfcb77",
            "build_fingerprint": "3".repeat(64), "provenance_sha256": "4".repeat(64),
            "provenance_asset_id": code * 10 + 1, "checksum_asset_id": code * 10 + 2,
            "checksum_sha256": "5".repeat(64), "checksum_size": 64, "provenance_size": 250,
            "run_id": 41, "run_attempt": 2, "job_id": 51, "artifact_id": 61,
        });
        row["release_operation_id"] =
            json!(serde_json::from_value::<ReleaseCandidate>(row.clone())
                .unwrap()
                .operation_id());
        row
    }

    fn envelope(candidates: Vec<Value>) -> Value {
        json!({"schema_version": 1, "state": "verified", "verified_at": 2000,
            "expires_at": 3800, "candidates": candidates})
    }

    #[test]
    fn highest_code_is_selected_within_channel_even_with_equal_base_version() {
        let feed: CandidateFeed = serde_json::from_value(envelope(vec![
            row(1004, "Pre-release", 1),
            row(1005, "Pre-release", 2),
            row(1006, "Latest", 1),
        ]))
        .unwrap();
        let pre = feed
            .select(WorkerReleaseChannel::PreRelease, 2001)
            .unwrap()
            .unwrap();
        let latest = feed
            .select(WorkerReleaseChannel::Latest, 2001)
            .unwrap()
            .unwrap();
        assert_eq!(pre.release_tag, "worker-v0.1.5-test.2");
        assert_eq!(latest.release_tag, "worker-v0.1.5");
        assert!(is_upgrade(pre, 1004));
        for code in [0, 1005, 1006] {
            assert!(!is_upgrade(pre, code));
        }
        assert!(is_upgrade(latest, 1005));
    }

    fn renamed(code: u64, channel: &str, sequence: u32) -> Value {
        let mut row = row(code, channel, sequence);
        for key in ["release_tag", "asset_name"] {
            row[key] = json!(row[key].as_str().unwrap().replace("worker-v", "worker-android-v"));
        }
        row["release_operation_id"] =
            json!(serde_json::from_value::<ReleaseCandidate>(row.clone())
                .unwrap()
                .operation_id());
        row
    }

    #[test]
    fn old_and_new_tag_names_work_in_one_list() {
        let feed: CandidateFeed = serde_json::from_value(envelope(vec![
            row(1006, "Latest", 1),
            renamed(1007, "Pre-release", 2),
            renamed(1008, "Latest", 1),
        ]))
        .unwrap();
        for (channel, tag) in [
            (WorkerReleaseChannel::PreRelease, "worker-android-v0.1.5-test.2"),
            (WorkerReleaseChannel::Latest, "worker-android-v0.1.5"),
        ] {
            assert_eq!(feed.select(channel, 2001).unwrap().unwrap().release_tag, tag);
        }
        // A new tag with an old file name, and the reverse, are rejected.
        for (key, value) in [
            ("asset_name", "ai-chess-arena-worker-v0.1.5-arm64.apk"),
            ("release_tag", "worker-v0.1.5"),
            ("release_tag", "worker-windows-v0.1.5"),
        ] {
            let mut mixed = renamed(1008, "Latest", 1);
            mixed[key] = json!(value);
            mixed["release_operation_id"] =
                json!(serde_json::from_value::<ReleaseCandidate>(mixed.clone())
                    .unwrap()
                    .operation_id());
            let feed: CandidateFeed = serde_json::from_value(envelope(vec![mixed])).unwrap();
            assert!(feed.select(WorkerReleaseChannel::Latest, 2001).is_err(), "{value}");
        }
    }

    #[test]
    fn operation_id_matches_the_registry_canonical_encoding() {
        // Independent expected SHA-256 from the Python release operation contract.
        let candidate: ReleaseCandidate = serde_json::from_value(row(1006, "Latest", 1)).unwrap();
        assert_eq!(
            candidate.operation_id(),
            "2add39c6e5d348f26d078c0b092f93f34a984455957704fcf7ccc7766c20d71d"
        );
    }

    #[test]
    fn rejects_changed_metadata_and_duplicate_fields() {
        let latest = row(1006, "Latest", 1);
        for (key, value) in [
            ("release_tag", json!("worker-v0.1.5-test.2")),
            ("asset_name", json!("../worker.apk")),
            ("asset_id", json!(0)),
            ("provenance_asset_id", latest["asset_id"].clone()),
            ("asset_size", json!(209715200)),
            ("version_code", json!(1007)),
            ("sequence", json!(2)),
            ("build_fingerprint", json!("A".repeat(64))),
            ("source_sha", json!("a".repeat(40))),
            ("channel", json!("unknown")),
        ] {
            let mut changed = latest.clone();
            changed[key] = value;
            let feed: CandidateFeed = serde_json::from_value(envelope(vec![changed])).unwrap();
            assert!(
                feed.select(WorkerReleaseChannel::Latest, 2001).is_err(),
                "{key}"
            );
        }
        let raw = latest.to_string().replacen('{', "{\"asset_id\":11,", 1);
        assert!(serde_json::from_str::<ReleaseCandidate>(&raw).is_err());
    }

    #[test]
    fn replacement_check_revokes_old_selection_and_late_results() {
        let candidate: ReleaseCandidate = serde_json::from_value(row(1006, "Latest", 1)).unwrap();
        let mut selection = ReleaseSelection::default();
        selection.begin("first".into());
        selection.finish("first", Some(candidate.clone())).unwrap();
        assert_eq!(selection.require("first"), Ok(&candidate));
        selection.begin("second".into());
        assert!(selection.require("first").is_err());
        assert!(selection.finish("first", Some(candidate.clone())).is_err());
        selection.finish("second", Some(candidate.clone())).unwrap();
        selection.invalidate("first");
        assert_eq!(selection.require("second"), Ok(&candidate));
        selection.invalidate("second");
        assert!(selection.require("second").is_err());
    }

    #[test]
    fn equality_binds_asset_and_source_evidence_beyond_operation_id() {
        let original = row(1006, "Latest", 1);
        let pinned: ReleaseCandidate = serde_json::from_value(original.clone()).unwrap();
        let mut changed = original;
        changed["asset_id"] = json!(999);
        let replacement: ReleaseCandidate = serde_json::from_value(changed).unwrap();
        assert_eq!(pinned.operation_id(), replacement.operation_id());
        assert!(replacement.validate().is_ok());
        assert_ne!(pinned, replacement);
    }

    #[test]
    fn rejects_unknown_stale_and_ambiguous_evidence() {
        let verified: CandidateFeed = serde_json::from_value(envelope(vec![])).unwrap();
        assert!(verified
            .select(WorkerReleaseChannel::Latest, 2001)
            .unwrap()
            .is_none());
        for now in [1999, 3800, 3801] {
            assert!(verified.select(WorkerReleaseChannel::Latest, now).is_err());
        }
        let mut unknown = envelope(vec![]);
        unknown["state"] = json!("unknown");
        let unknown: CandidateFeed = serde_json::from_value(unknown).unwrap();
        assert!(unknown.select(WorkerReleaseChannel::Latest, 2001).is_err());
        let release = row(1006, "Latest", 1);
        let duplicate: CandidateFeed =
            serde_json::from_value(envelope(vec![release.clone(), release])).unwrap();
        assert!(duplicate
            .select(WorkerReleaseChannel::Latest, 2001)
            .is_err());
    }
}
