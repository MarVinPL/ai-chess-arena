"""Issue #375: Android Worker sends observational update history.

Cross-checks the native Rust event builder against the server schema in
remote_worker_update_events.py so the two cannot drift silently.
"""
import re
from pathlib import Path

import remote_worker_update_events as events

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "remote_worker_gui/src-tauri/src"
EVENTS = (SRC / "android_update_events.rs").read_text(encoding="utf-8")
LIB = (SRC / "lib.rs").read_text(encoding="utf-8")
COORDINATOR = (SRC / "android_update_coordinator.rs").read_text(encoding="utf-8")
UI = (ROOT / "remote_worker_gui/public/index.html").read_text(encoding="utf-8")


def _json_keys():
    body = EVENTS.split("Some(json!({", 1)[1].split("}))", 1)[0]
    return re.findall(r'^\s*"([a-z_]+)":', body, re.M)


def test_native_event_fields_match_server_schema():
    assert sorted(_json_keys()) == sorted(events.EVENT_FIELDS)
    assert '"schema_version": 1' in EVENTS


def test_native_phase_outcome_and_reason_names_are_accepted_by_server():
    names = set(re.findall(r'Self::\w+(?:\(_\))? => "([a-z_]+)"', EVENTS.split("fn name(self)", 1)[1].split("fn outcome", 1)[0]))
    assert names == set(events.PHASE_RANK)
    reasons = set(re.findall(r'Some\("([a-z_]+)"\)', EVENTS.split("fn reason_code(self)", 1)[1].split("\n    }\n", 1)[0]))
    assert reasons <= events.REASON_CODES["failed"] | events.REASON_CODES["cancelled"]
    # Only the post-restart confirmation may claim Package Manager evidence.
    assert 'if phase == Phase::ConfirmedAfterRestart { "package_manager" } else { "declared" }' in EVENTS


def test_events_are_best_effort_and_ordered():
    assert '"update-event")' in COORDINATOR
    body = COORDINATOR.split("pub(crate) async fn post_update_event(", 1)[1].split("\n}\n", 1)[0]
    assert "crate::bounded_json_response(response, 4096).await" in body
    assert 'Some("accepted" | "duplicate")' in body
    assert "unbounded_channel" in EVENTS and "let _ = deliver(report).await;" in EVENTS
    # A report can never turn into an error of the update command.
    assert "pub(crate) fn report(" in EVENTS and "-> Result" not in EVENTS.split("pub(crate) fn report(", 1)[1].split("{", 1)[0]


def test_update_flow_reports_each_phase_after_it_happened():
    download = LIB.split("async fn download_worker_apk(", 1)[1].split("\n}\n", 1)[0]
    assert download.index("Phase::DownloadStarted") < download.index("stage_candidate(")
    assert download.index("stage_candidate(") < download.index("Phase::Downloaded")
    assert "Phase::Failed(FailReason::DownloadError)" in download
    verify = LIB.split("async fn verify_downloaded_worker_apk(", 1)[1].split("\n}\n", 1)[0]
    assert verify.index("inspect_pinned_apk(") < verify.index("Phase::Verified")
    install = LIB.split("async fn install_downloaded_worker_apk(", 1)[1].split("\n}\n", 1)[0]
    assert install.index("commit_staged_session(session_id)?") < install.index("Phase::InstallSubmitted")
    assert install.index("Phase::AwaitingConsent") < install.index("Phase::InstallSubmitted")
    reconcile = LIB.split("async fn reconcile_installed_worker_update(", 1)[1].split("\n}\n", 1)[0]
    assert reconcile.index("record_install_release(") < reconcile.index("Phase::ConfirmedAfterRestart")
    # Success is reported only for the exact target version, not for a newer one.
    success = reconcile.index("InstallOutcome::Installed if latest.identity().long_version_code == target")
    assert success < reconcile.index("Phase::ConfirmedAfterRestart") < reconcile.index("_ => Phase::Cancelled(")
    assert "operation_id: intent.correlation.clone()" in reconcile


def test_intent_correlation_is_never_reused_on_retry():
    install = LIB.split("async fn install_downloaded_worker_apk(", 1)[1].split("\n}\n", 1)[0]
    assert "if used.contains(&selection_id)" in install
    assert "getrandom::fill(&mut random)" in install


def test_ui_passes_only_history_target_to_download_and_verify():
    assert "invoke('download_worker_apk',{selectionId,...updateHistoryTarget()})" in UI
    assert "invoke('verify_downloaded_worker_apk',{selectionId,...updateHistoryTarget()})" in UI
    assert "function updateHistoryTarget(){" in UI
