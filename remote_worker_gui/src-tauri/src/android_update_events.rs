//! Issue #375: observational Android update history (WorkerUpdateEvent,
//! schema 1) sent to `/api/remote-workers/update-event`.
//!
//! Reporting is strictly best effort. An event is sent after the step it
//! describes has already happened; a lost, rejected or delayed event never
//! changes the update flow, never authorizes installation, never releases a
//! coordinator hold and never replaces PendingHold/PendingInstall. Only
//! `confirmed_after_restart` with a Package Manager observation of the target
//! versionCode counts as success on the server.
use serde_json::{json, Value};

/// Ordered phases of one update operation, exactly as the server ranks them.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Phase {
    DownloadStarted,
    Downloaded,
    Verified,
    AwaitingConsent,
    InstallSubmitted,
    /// Package Manager reports the journaled target versionCode after restart.
    ConfirmedAfterRestart,
    Failed(FailReason),
    Cancelled(CancelReason),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum FailReason {
    DownloadError,
    SignatureMismatch,
    /// Part of the server contract; the app always knows a more exact reason today.
    #[cfg_attr(not(test), allow(dead_code))]
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum CancelReason {
    Unknown,
}

impl Phase {
    fn name(self) -> &'static str {
        match self {
            Self::DownloadStarted => "download_started",
            Self::Downloaded => "downloaded",
            Self::Verified => "verified",
            Self::AwaitingConsent => "awaiting_consent",
            Self::InstallSubmitted => "install_submitted",
            Self::ConfirmedAfterRestart => "confirmed_after_restart",
            Self::Failed(_) => "failed",
            Self::Cancelled(_) => "cancelled",
        }
    }

    fn outcome(self) -> &'static str {
        match self {
            Self::ConfirmedAfterRestart => "succeeded",
            Self::Failed(_) => "failed",
            Self::Cancelled(_) => "cancelled",
            _ => "pending",
        }
    }

    fn reason_code(self) -> Option<&'static str> {
        match self {
            Self::Failed(FailReason::DownloadError) => Some("download_error"),
            Self::Failed(FailReason::SignatureMismatch) => Some("signature_mismatch"),
            Self::Failed(FailReason::Unknown) | Self::Cancelled(CancelReason::Unknown) => Some("unknown"),
            _ => None,
        }
    }
}

/// Issue #487: the few phases worth an entry in the local notification center.
#[cfg(any(target_os = "android", all(test, target_os = "linux")))]
fn notice(op: &UpdateOperation, phase: Phase) -> Option<crate::worker_notifications::Notice> {
    use crate::worker_notifications::{Kind, Notice};
    let kind = match phase {
        Phase::Verified => Kind::UpdateVerified,
        Phase::ConfirmedAfterRestart => Kind::UpdateInstalled,
        Phase::Cancelled(_) => Kind::UpdateNotInstalled,
        Phase::Failed(_) => Kind::UpdateFailed,
        // Accepted requests and callbacks are not results.
        Phase::DownloadStarted | Phase::Downloaded | Phase::AwaitingConsent | Phase::InstallSubmitted => return None,
    };
    Some(Notice { version_code: op.target_version_code, ..Notice::new(kind, &op.operation_id) })
}

/// Identity of one operation. `operation_id` is the opaque native release
/// selection ID (later stored as the session intent correlation), never a
/// value invented by JavaScript.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct UpdateOperation {
    pub(crate) operation_id: String,
    pub(crate) previous_version_code: Option<u64>,
    pub(crate) target_version_code: Option<u64>,
    pub(crate) release_identity: Option<String>,
    pub(crate) channel: Option<&'static str>,
}

const MAX_VERSION_CODE: u64 = (1 << 53) - 1;

fn lowercase_hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn valid_code(code: Option<u64>) -> bool {
    code.is_none_or(|code| (1..=MAX_VERSION_CODE).contains(&code))
}

/// Build one schema 1 event. Returns None (nothing is sent) for any value
/// the coordinator would reject, so a bad report can never be "fixed up".
pub(crate) fn event_body(
    op: &UpdateOperation, phase: Phase, event_id: &str, observed_at: u64,
) -> Option<Value> {
    if !lowercase_hex(&op.operation_id, 32) || !lowercase_hex(event_id, 32)
        || event_id == op.operation_id
        || !valid_code(op.previous_version_code) || !valid_code(op.target_version_code)
        || matches!((op.previous_version_code, op.target_version_code), (Some(p), Some(t)) if t <= p)
        || op.release_identity.as_deref().is_some_and(|id| !lowercase_hex(id, 64))
        || !matches!(op.channel, None | Some("latest") | Some("pre-release"))
        || !(1..i64::MAX as u64).contains(&observed_at)
        || (phase == Phase::ConfirmedAfterRestart && op.target_version_code.is_none())
    {
        return None;
    }
    let evidence = if phase == Phase::ConfirmedAfterRestart { "package_manager" } else { "declared" };
    Some(json!({
        "schema_version": 1,
        "event_id": event_id,
        "operation_id": op.operation_id,
        "phase": phase.name(),
        "previous_version_code": op.previous_version_code,
        "target_version_code": op.target_version_code,
        "release_identity": op.release_identity,
        "channel": op.channel,
        "outcome": phase.outcome(),
        "reason_code": phase.reason_code(),
        "evidence_kind": evidence,
        "observed_at": observed_at,
    }))
}

#[cfg(target_os = "android")]
mod sender {
    use super::{event_body, Phase, UpdateOperation};
    use std::sync::OnceLock;
    use tokio::sync::mpsc::{unbounded_channel, UnboundedSender};

    struct Report {
        server: String,
        worker_id: String,
        event: serde_json::Value,
        notice: Option<crate::worker_notifications::Notice>,
    }

    // One sequential queue keeps phases in the order they happened: the
    // coordinator rejects an event that does not advance its operation.
    fn queue() -> &'static UnboundedSender<Report> {
        static QUEUE: OnceLock<UnboundedSender<Report>> = OnceLock::new();
        QUEUE.get_or_init(|| {
            let (tx, mut rx) = unbounded_channel::<Report>();
            tauri::async_runtime::spawn(async move {
                while let Some(report) = rx.recv().await {
                    // Errors are deliberately ignored: history is observational.
                    let _ = deliver(report).await;
                }
            });
            tx
        })
    }

    async fn deliver(mut report: Report) -> Result<(), String> {
        let _credential_use = crate::credential_use_permit()?;
        let token = crate::token_entry()?.get_password(&report.server, &report.worker_id)?;
        // Local entry, kept also when the Arena cannot be reached.
        if let Some(notice) = report.notice.take() {
            crate::worker_notifications::note(&report.server, &report.worker_id, notice);
        }
        crate::android_update_coordinator::post_update_event(
            &report.server, &report.worker_id, &token, report.event,
        ).await
    }

    /// Queue one event observed now. Never blocks and never fails the caller.
    pub(crate) fn report(server: Option<&str>, worker_id: Option<&str>, op: &UpdateOperation, phase: Phase) {
        let (Some(server), Some(worker_id)) = (server, worker_id) else { return };
        if server.is_empty() || worker_id.is_empty() { return; }
        let Ok(event_id) = crate::android_update_coordinator::random_nonce() else { return };
        let Ok(now_ms) = crate::android_update_coordinator::system_unix_ms() else { return };
        let Some(event) = event_body(op, phase, &event_id, now_ms / 1000) else { return };
        let _ = queue().send(Report { server: server.to_owned(), worker_id: worker_id.to_owned(), event,
            notice: super::notice(op, phase) });
    }
}

#[cfg(target_os = "android")]
pub(crate) use sender::report;

#[cfg(test)]
mod tests {
    use super::*;

    fn op() -> UpdateOperation {
        UpdateOperation {
            operation_id: "a".repeat(32),
            previous_version_code: Some(1006),
            target_version_code: Some(1007),
            release_identity: Some("b".repeat(64)),
            channel: Some("latest"),
        }
    }

    #[test]
    fn event_matches_server_schema_one() {
        let body = event_body(&op(), Phase::Verified, &"c".repeat(32), 1_800_000_000).unwrap();
        let keys: Vec<_> = body.as_object().unwrap().keys().cloned().collect();
        let mut expected = vec![
            "schema_version", "event_id", "operation_id", "phase", "previous_version_code",
            "target_version_code", "release_identity", "channel", "outcome", "reason_code",
            "evidence_kind", "observed_at",
        ];
        expected.sort();
        let mut keys = keys;
        keys.sort();
        assert_eq!(keys, expected);
        assert_eq!(body["phase"], "verified");
        assert_eq!(body["outcome"], "pending");
        assert_eq!(body["reason_code"], Value::Null);
        assert_eq!(body["evidence_kind"], "declared");
    }

    #[test]
    fn only_confirmation_claims_package_manager_evidence() {
        let ok = event_body(&op(), Phase::ConfirmedAfterRestart, &"c".repeat(32), 1).unwrap();
        assert_eq!(ok["evidence_kind"], "package_manager");
        assert_eq!(ok["outcome"], "succeeded");
        let mut unknown_target = op();
        unknown_target.target_version_code = None;
        assert!(event_body(&unknown_target, Phase::ConfirmedAfterRestart, &"c".repeat(32), 1).is_none());
        for phase in [Phase::DownloadStarted, Phase::Downloaded, Phase::AwaitingConsent,
                      Phase::InstallSubmitted, Phase::Failed(FailReason::Unknown)] {
            assert_eq!(event_body(&op(), phase, &"c".repeat(32), 1).unwrap()["evidence_kind"], "declared");
        }
    }

    #[test]
    fn terminal_phases_carry_allowed_reason_codes() {
        let failed = event_body(&op(), Phase::Failed(FailReason::DownloadError), &"c".repeat(32), 1).unwrap();
        assert_eq!((failed["outcome"].as_str(), failed["reason_code"].as_str()), (Some("failed"), Some("download_error")));
        let sig = event_body(&op(), Phase::Failed(FailReason::SignatureMismatch), &"c".repeat(32), 1).unwrap();
        assert_eq!(sig["reason_code"], "signature_mismatch");
        let cancelled = event_body(&op(), Phase::Cancelled(CancelReason::Unknown), &"c".repeat(32), 1).unwrap();
        assert_eq!((cancelled["outcome"].as_str(), cancelled["reason_code"].as_str()), (Some("cancelled"), Some("unknown")));
    }

    #[test]
    #[cfg(target_os = "linux")]
    fn only_verified_or_final_phases_become_notifications() {
        use crate::worker_notifications::Kind;
        for (phase, kind) in [
            (Phase::DownloadStarted, None), (Phase::Downloaded, None), (Phase::AwaitingConsent, None),
            (Phase::InstallSubmitted, None), (Phase::Verified, Some(Kind::UpdateVerified)),
            (Phase::ConfirmedAfterRestart, Some(Kind::UpdateInstalled)),
            (Phase::Cancelled(CancelReason::Unknown), Some(Kind::UpdateNotInstalled)),
            (Phase::Failed(FailReason::DownloadError), Some(Kind::UpdateFailed)),
        ] {
            let made = notice(&op(), phase);
            assert_eq!(made.as_ref().map(|n| n.kind), kind);
            assert!(made.is_none_or(|n| n.version_code == Some(1007)));
        }
    }

    #[test]
    fn invalid_values_are_never_sent() {
        let event = "c".repeat(32);
        let mut bad = op();
        bad.operation_id = "A".repeat(32);
        assert!(event_body(&bad, Phase::Verified, &event, 1).is_none());
        assert!(event_body(&op(), Phase::Verified, &"a".repeat(32), 1).is_none(), "event id == operation id");
        assert!(event_body(&op(), Phase::Verified, "short", 1).is_none());
        let mut older = op();
        older.target_version_code = Some(1006);
        assert!(event_body(&older, Phase::Verified, &event, 1).is_none());
        let mut zero = op();
        zero.previous_version_code = Some(0);
        assert!(event_body(&zero, Phase::Verified, &event, 1).is_none());
        let mut identity = op();
        identity.release_identity = Some("x".repeat(64));
        assert!(event_body(&identity, Phase::Verified, &event, 1).is_none());
        let mut channel = op();
        channel.channel = Some("beta");
        assert!(event_body(&channel, Phase::Verified, &event, 1).is_none());
        assert!(event_body(&op(), Phase::Verified, &event, 0).is_none());
    }

    #[test]
    fn unknown_previous_version_is_allowed_before_verification() {
        let mut early = op();
        early.previous_version_code = None;
        let body = event_body(&early, Phase::DownloadStarted, &"c".repeat(32), 1).unwrap();
        assert_eq!(body["previous_version_code"], Value::Null);
        assert_eq!(body["target_version_code"], 1007);
    }
}
