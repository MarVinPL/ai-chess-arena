"""Native on-phone (Termux llama.cpp) inference regression and fail-closed UI."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = (ROOT / "remote_worker_gui/src-tauri/src/android_local_llama.rs").read_text()
LIB = (ROOT / "remote_worker_gui/src-tauri/src/lib.rs").read_text()
COORD = (ROOT / "remote_worker_gui/src-tauri/src/android_update_coordinator.rs").read_text()
UI = (ROOT / "remote_worker_gui/public/index.html").read_text()
DELIVERY = (ROOT / "remote_worker_inference_delivery.py").read_text()


def test_on_device_computation_never_uses_arena_or_arbitrary_model_endpoint():
    assert 'const LOCAL_SERVER: &str = "http://127.0.0.1:8088"' in LOCAL
    assert 'format!("{LOCAL_SERVER}/completion")' in LOCAL
    assert 'format!("{LOCAL_SERVER}/v1/models")' in LOCAL
    assert '.no_proxy()' in LOCAL
    assert "http://0.0.0.0" not in LOCAL
    assert 'fn model_alias_matches(models: &Value, expected: &str)' in LOCAL
    assert 'data.len() == 1' in LOCAL
    assert "NOT cryptographic verification" in LOCAL or "NOT cryptographic" in LOCAL


def test_phone_inference_receives_own_job_and_checks_lease_after_generation():
    assert 'async fn execute_phone_inference_once(' in LIB
    assert 'cfg(not(target_os = "android"))' in LIB
    assert 'android_local_llama::acquire_generation()?' in LIB
    assert 'android_local_llama::infer_local_uci(job).await?' in LIB
    assert LIB.count('android_update_coordinator::fetch_my_inference_job(') >= 2
    assert 'again.get("job") != Some(job)' in LIB
    assert 'android_update_recovery::load_pending()?.is_some()' in LIB
    assert 'android_update_coordinator::submit_my_inference_move(' in LIB
    assert 'submit_my_inference_move(' in COORD


def test_uci_format_and_model_alias_have_rust_unit_tests():
    assert "fn only_exact_uci_is_accepted()" in LOCAL
    assert "fn model_routing_alias_must_match_exactly()" in LOCAL
    assert "parse_exact_uci_answer(generated)" in LOCAL
    assert 'b"a"' not in LOCAL or "sha256" in LOCAL


def test_phone_start_pause_stop_are_honest_and_foreground_only():
    assert 'invoke("execute_phone_inference_once"' not in UI
    assert "invoke('execute_phone_inference_once'" in UI
    assert "invoke('phone_inference_supported')" in UI
    assert 'let phoneWorkerEnabled=false' in UI
    assert 'if(!phonePaired||!phoneWorkerEnabled||phoneWorkerRunning||document.hidden' in UI
    assert "phoneWorkerEnabled=false" in UI
    assert "Nowe zadania wstrzymane." in UI or "Nowe zadania na telefonie zostały wstrzymane." in UI
    assert "Lokalna inferencja zatrzymana:" in UI
    assert "Start lokalnie" in UI
    assert "Pauza po ruchu" in UI


def test_local_model_probe_and_ready_auth_are_required_before_dispatch():
    assert "pub(crate) async fn probe_local_model_alias()" in LOCAL
    assert 'format!("{LOCAL_SERVER}/v1/models")' in LOCAL
    assert 'let model_alias = android_local_llama::probe_local_model_alias().await?' in LIB
    assert 'android_update_coordinator::announce_phone_ready(' in LIB
    assert 'async fn announce_phone_ready(' in COORD
    assert 'register_local_ready(' in DELIVERY


def test_results_once_submitted_are_not_recomputed():
    assert 'SELECT 1 FROM worker_inference_results' in DELIVERY
    assert '"state": "awaiting_arena"' in DELIVERY
    assert '"awaiting_arena"' in COORD


def test_phone_model_is_restricted_to_arenas_canonical_legal_moves():
    assert "validated.legal_moves.as_ref()" in LOCAL
    assert "crate::validate_pending_worker_job(&validated)" in LOCAL
    assert "moves.windows(2).all" in LIB
    assert 'Legal UCI moves:' in LOCAL
    assert 'request["grammar"] = json!(grammar)' in LOCAL
    assert 'legal_moves.contains(&proposed.as_str())' in LOCAL
    assert 'matches!((version, job.len()), (1, 6) | (2, 7) | (3, 8) | (4, 9) | (5, 10))' in COORD
    assert 'let legal = job.get("legal_moves").and_then(Value::as_array)' in COORD
    assert 'job.get("lease_token").and_then(Value::as_str)' in COORD
    assert 'return Ok(serde_json::json!({"state": "blocked"}));' in COORD


def test_real_phone_inference_checks_authenticated_stop_at_both_boundaries():
    assert 'async fn check_phone_stop_gate(' in LIB
    assert 'android_update_coordinator::poll_pause_instruction(' in LIB
    assert 'StopInstruction::StopCheckpoint { job_id: requested, .. }' in LIB
    assert 'StopInstruction::AwaitReconciliation | StopInstruction::Blocked' in LIB
    assert LIB.count('check_phone_stop_gate(&server, &worker_id, &token, job_id).await?') == 2
    block = LIB.split('async fn execute_phone_inference_once(', 1)[1].split(
        '/// Arena is the sole owner of the chessboard', 1
    )[0]
    first = block.index('check_phone_stop_gate(&server, &worker_id, &token, job_id).await?')
    infer = block.index('android_local_llama::infer_local_uci(job).await?')
    second = block.rindex('check_phone_stop_gate(&server, &worker_id, &token, job_id).await?')
    submit = block.index('android_update_coordinator::submit_my_inference_move(')
    assert first < infer < second < submit
    assert 'android_local_llama::generation_active()' in LIB
    install = LIB.split('async fn install_downloaded_worker_apk(', 1)[1].split(
        '/// Inspect only the job that Arena', 1
    )[0]
    assert 'generation_active()' in install
    assert 'Telefon aktualnie oblicza ruch' in install


def test_android_diagnostic_is_bounded_and_read_only():
    probe = LOCAL.split('async fn inspect_model_alias()', 1)[1].split('fn parse_model_alias(', 1)[0]
    assert '.no_proxy()' in probe
    assert '.redirect(reqwest::redirect::Policy::none())' in probe
    assert 'response.chunk().await' in probe
    assert 'chunk.len() > LIMIT - body.len()' in probe
    assert 'response.bytes()' not in probe
    section = LIB.split('async fn inspect_phone_local_model()', 1)[1].split(
        '// The desktop app connects outbound only', 1)[0]
    assert 'diagnostic_model_status().await' in section
    assert 'announce_phone_ready' not in section
    assert 'inspect_phone_local_model,' in LIB
    assert 'LOCAL_OPERATION_ACTIVE' in LOCAL
    assert 'diagnostic_and_generation_exclude_each_other_without_false_running' in LOCAL


def test_android_diagnostic_foreground_and_distinct_statuses():
    section = UI.split('async function checkPhoneLocalModel(', 1)[1].split(
        'const phoneStartButton', 1)[0]
    assert 'document.hidden' in section
    assert 'phoneWorkerEnabled' in section
    assert "invoke('phone_inference_supported')" in section
    assert "invoke('inspect_phone_local_model')" in section
    assert 'Date.now()-localModelLastCheck<30000' in section
    assert "result?.state==='incompatible'" in section
    assert "result?.state==='busy'" in section
    assert 'result.alias.slice(0,12)' in section
    assert 'activatePhoneJobPolling' not in section
    assert 'nie potwierdza integralności pliku GGUF' in UI


def test_native_stop_delivery_ends_the_dispatch_invocation():
    dispatch = LIB.split('async fn execute_phone_inference_once(', 1)[1].split(
        '/// Arena is the sole owner of the chessboard', 1
    )[0]
    permit = dispatch.index('acquire_supervisor_recovery()?')
    token = dispatch.index('get_password(&server, &worker_id)?')
    drain = dispatch.index('.drain_pending(&permit, &server, &worker_id, &token).await?')
    delivered = dispatch.index('return Ok(serde_json::json!({"state": "stop_report_delivered"}))')
    update_gate = dispatch.index('android_update_recovery::load_pending()?')
    fetch = dispatch.index('fetch_my_inference_job')
    assert permit < token < drain < delivered < update_gate < fetch
    recovery = dispatch.split('if let Some(handoff) = android_supervisor_handoff::read()?', 1)[1].split('if !android_native_executor::NATIVE_DISPATCH_ENABLED', 1)[0]
    assert recovery.index('handoff.verify_binding') < recovery.index('drain_pending')
    assert recovery.index('HandoffStatus::Terminated(proof)') < recovery.index('android_supervisor_handoff::clear(proof)')
    assert 'return Ok(serde_json::json!({"state": "awaiting_supervisor"}))' in recovery

    stopped = UI.split("result?.state==='stop_report_delivered'", 1)[1].split('}else if', 1)[0]
    assert 'phoneWorkerEnabled=false' in stopped


def test_native_stop_serializes_token_changes_and_installation():
    for command, mutation in (
        ('store_worker_token', 'commit_registration'),
        ('forget_worker_token', 'delete_credential'),
    ):
        block = LIB.split(f'fn {command}(', 1)[1].split('#[tauri::command]', 1)[0]
        android = block.split('#[cfg(target_os = "android")]', 1)[1]
        assert android.index('acquire_local_operation()?') < android.index('credential_change_gate()?') < android.index(mutation)

    install = LIB.split('async fn install_downloaded_worker_apk(', 1)[1].split(
        '// Caller holds the generation permit', 1
    )[0]
    assert install.index('acquire_local_operation()?') < install.index('StopOutbox.load()') < install.index('reserve_update(')


def test_native_dispatch_is_enabled_in_process_and_never_falls_back():
    executor = (ROOT / "remote_worker_gui/src-tauri/src/android_native_executor.rs").read_text()
    dispatch = LIB.split('async fn execute_phone_inference_once(', 1)[1].split(
        '/// Arena is the sole owner of the chessboard', 1
    )[0]
    assert 'const NATIVE_DISPATCH_ENABLED: bool = true;' in executor
    assert 'const SUPERVISOR_HANDOFF_ENABLED: bool = false;' in executor
    native = dispatch.split('DispatchRoute::NativeV4 => {', 1)[1].split(
        'DispatchRoute::Blocked =>', 1
    )[0]
    assert 'return match android_native_executor::run(server, worker_id, permit, _credential_use, assignment).await?' in native
    assert 'infer_local_uci' not in native
    assert 'if !NATIVE_DISPATCH_ENABLED' in executor
    assert 'fetch_native_inference_job' in executor
    assert 'fetch_my_inference_job' in dispatch
    assert 'DispatchRoute::Legacy => permit.mark_legacy_generation()' in dispatch
    assert 'infer_local_uci' not in executor
    # Recovery and credential binding precede routing; v4 never reaches the
    # legacy adapter, including when the native route is explicitly blocked.
    assert dispatch.index('.drain_pending(') < dispatch.index('dispatch_route(')
    assert dispatch.index('get_password(&server, &worker_id)?') < dispatch.index('dispatch_route(')
    assert dispatch.index('DispatchRoute::Blocked => return') < dispatch.index('infer_local_uci(')


def test_native_readiness_uses_verified_cache_record_not_termux_alias():
    """#829: with native dispatch ON the phone advertises the recorded
    verified cache model as protocol 4; the Termux alias stays protocol 3."""
    readiness = (ROOT / "remote_worker_gui/src-tauri/src/android_native_readiness.rs").read_text()
    assert "pub(crate) const NATIVE_PROTOCOL_VERSION: u8 = 4;" in readiness
    once = LIB.split("async fn execute_phone_inference_once(", 1)[1].split(
        "/// Arena is the sole owner of the chessboard", 1)[0]
    native = once.split("if android_native_executor::NATIVE_DISPATCH_ENABLED {\n                // #829", 1)[1].split(
        "let model_alias = android_local_llama::probe_local_model_alias().await?", 1)[0]
    assert "android_native_readiness::current(&root)" in native
    assert "NATIVE_PROTOCOL_VERSION" in native
    assert "probe_local_model_alias" not in native
    assert '"no_native_model"' in native
    assert "android_update_coordinator::PHONE_PROTOCOL_VERSION," in once
    assert "(3 | 4, None) => true," in COORD and '(5, Some("llama.cpp" | "nord")) => true,' in COORD
    prepare = LIB.split("async fn prepare_reserved_phone_gguf(", 1)[1].split("#[tauri::command]", 1)[0]
    assert prepare.index("download_reserved_preparation(") < prepare.index("record_native_ready(&path)?")
