"""Regression guards for bounded untrusted HTTPS response parsing in Worker."""
from pathlib import Path
import re

SOURCE = (Path(__file__).resolve().parents[1] /
          "remote_worker_gui/src-tauri/src/lib.rs")


def _function_body(source: str, name: str) -> str:
    match = re.search(rf"(?m)^([ \t]*)(?:pub(?:\([^\n)]*\))? )?async fn {name}\b", source)
    assert match, f"Missing Rust function: {name}"
    # Also delimit functions nested in the interrupted-update module.
    end = source.find("\n" + match.group(1) + "}", match.end())
    assert end != -1
    return source[match.start():end]


def test_bounded_reader_checks_claimed_and_actual_bytes_before_json():
    text = SOURCE.read_text(encoding="utf-8")
    body = _function_body(text, "bounded_response_bytes")
    assert "response.content_length()" in body
    assert "n > limit as u64" in body
    assert "while let Some(chunk) = response.chunk().await" in body
    assert "chunk.len() > limit - bytes.len()" in body
    assert body.index("chunk.len() > limit - bytes.len()") < body.index("bytes.extend_from_slice(&chunk)")
    parser = _function_body(text, "bounded_json_response")
    assert parser.index("bounded_response_bytes(response, limit).await?") < parser.index("serde_json::from_slice(&bytes)")


def test_worker_update_safety_json_is_bounded():
    source = SOURCE.read_text(encoding="utf-8")
    body = _function_body(source, "update_safety")  # shared with the install tap
    assert "bounded_json_response(response, 4096).await?" in body
    assert ".json().await" not in body
    assert 'fresh_authenticated_idle(&data, &worker_id, &nonce, now)' in body
    assert 'Ok("unknown".into())' in body
    assert 'if state == "running"' in body
    coordinator = (SOURCE.parent / "android_update_coordinator.rs").read_text()
    for key in ('"authenticated"', '"source"', '"worker_id"', '"nonce"', '"active_tasks"', '"checked_at_unix_ms"'):
        assert key in coordinator.split('fn fresh_authenticated_idle(', 1)[1].split('\n}', 1)[0]


def test_worker_release_metadata_json_is_bounded():
    source = SOURCE.read_text(encoding="utf-8")
    body = _function_body(source, "check_worker_release")
    fetch = _function_body(source, "fetch_worker_releases")
    android = _function_body(source, "fetch_android_release_candidates")
    assert "bounded_json_response(response, 1024 * 1024).await" in fetch
    assert "bounded_json_response(response, 256 * 1024).await" in android
    assert "https_only(true)" in android
    assert "Policy::none()" in android
    assert "check_android_worker_release(channel).await" in body
    assert ".json().await" not in android
    assert ".json().await" not in fetch


def test_all_native_coordinator_json_replies_are_bounded():
    coordinator = (SOURCE.parent / "android_update_coordinator.rs").read_text()
    assert not re.search(r"\.json\(\)\.await", coordinator)
    limits = {
        "request_journal_init": "4096",
        "complete_journal_init": "4096",
        "reserve_update": "4096",
        "request_receipt": "4096",
        "reserve": "4096",
        "inspect_pending_update": "4096",
        "release_update": "4096",
        "announce_phone_ready": "4096",
        "submit_bound_inference_move": "4096",
        "offer_supervisor_handoff": "4096",
        "fetch_supervised_handoff_status": "4096",
        "fetch_supervised_stop_proof": "4096",
        "fetch_native_inference_job": "32 * 1024",
        "fetch_my_approved_gguf": "4096",
        "fetch_resource_reservation": "8192",
        "fetch_worker_board_view": "4096",
        "fetch_resume_status": "4096",
        "poll_pause_instruction": "4096",
        "post_update_event": "4096",
        # #830: one transport, every caller passes a literal bound (checked below).
        "post_preparation": "limit",
    }
    assert coordinator.count("crate::bounded_json_response(") == len(limits)
    for name, limit in limits.items():
        body = _function_body(coordinator, name)
        assert re.search(rf"crate::bounded_json_response\((?:response|reply), {re.escape(limit)}\)\.await", body), name
    for name, bound in (("list_preparation_models", "64 * 1024"), ("request_preparation", "8192"),
                        ("complete_preparation", "4096")):
        assert re.search(rf"post_preparation\([^;]*, {re.escape(bound)}\)\.await", _function_body(coordinator, name)), name

def test_native_stop_recovery_reply_is_bounded():
    coordinator = (SOURCE.parent / "android_update_coordinator.rs").read_text()
    body = _function_body(coordinator, "stop_request")
    transport = _function_body(coordinator, "stop_request_at")
    assert '"native-stop-recovery"' in body and '"native-stop-report"' in body
    assert "random_nonce()" in body and "update_http_client()" in body
    assert "stop_request_at(" in body
    assert "crate::bounded_response_bytes(response, 4096).await" in transport
    assert "parse_stop_reply(route, base, worker, nonce, report, &body)" in transport
    assert ".json().await" not in transport
    assert "VerifiedStopReceipt::validate(base, worker, nonce, report, body)" in coordinator


def test_resource_reservation_replies_are_bounded_before_binding_validation():
    coordinator = (SOURCE.parent / "android_update_coordinator.rs").read_text()
    body = _function_body(coordinator, "fetch_resource_reservation")
    assert '"resource-poll"' in body and '"resource-validate"' in body
    assert "random_nonce()?" in body
    assert "update_http_client()?.post(coordinator_endpoint(base, action)?)" in body
    assert body.index("bounded_json_response(response, 8192).await") < body.index("ResourceReservation::parse(")
    assert "previous.same_binding(current)" in body
    assert ".json().await" not in body
