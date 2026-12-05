from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
SRC = ROOT / "src-tauri/src"

def test_android_journal_slots_are_native_and_private():
    for filename, slot in (("android_update_recovery.rs", "PendingHold"),
                           ("android_update_install_journal.rs", "PendingInstall")):
        code = (SRC / filename).read_text()
        assert '#[cfg(not(target_os = "android"))]\nfn entry()' in code
        assert f'credential_journal::read(crate::credential_vault::Slot::{slot})' in code
        assert 'credential_journal::insert' in code
        assert 'credential_journal::delete_expected' not in code
    kotlin = (ROOT / "android/WorkerCredentialVault.kt").read_text()
    assert 'journalKey(name, false)' in kotlin
    assert 'noBackupFilesDir' in kotlin
    assert 'cipher.updateAAD(name.toByteArray' in kotlin
    assert 'check(journalLoad(context, name) == expected)' in kotlin
    assert 'journalInsert' not in (SRC / "lib.rs").read_text()

def test_change_gate_fences_reservation_and_token_mutations():
    lib = (SRC / "lib.rs").read_text()
    for name in ("store_worker_token", "forget_worker_token"):
        section = lib.split("fn " + name, 1)[1].split("#[tauri::command]", 1)[0]
        assert section.index("credential_change_gate()?") < section.index("token_entry()?")
        if name == "store_worker_token":
            android = section.split('#[cfg(target_os = "android")]', 1)[1]
            assert android.index("authenticate_registration") < android.index(".await?") < android.index("credential_change_gate()?")
            assert android.index("credential_change_gate()?") < android.index("commit_registration")
    guard = lib.split("fn ensure_no_pending_update()", 1)[1].split("#[derive", 1)[0]
    assert "android_update_install_journal::load()?" in guard
    coordinator = (SRC / "android_update_coordinator.rs").read_text().split("async fn reserve_update", 1)[1]
    assert coordinator.index("credential_change_gate()?") < coordinator.index("get_password(base, worker_id)?") < coordinator.index("save_pending(&pending)?") < coordinator.index(".send().await")
    journal = (SRC / "credential_journal.rs").read_text()
    assert "State::Uncertain | State::Uninitialized" in journal
    assert "f.sync_all()" in journal
    assert "credential_migration" not in journal
    assert "initialize_empty" not in lib

def test_failed_marker_commit_fences_process_and_install_status():
    journal = (SRC / "credential_journal.rs").read_text()
    assert "Mutex<bool>" in journal
    for action in ("recover_install_release", "record_install_release", "insert"):
        method = journal.split("pub(crate) fn " + action + "(", 1)[1].split("pub(crate) fn ", 1)[0]
        assert "*guard = true" in method
    stop = journal.split("fn native_stop_insert(", 1)[1].split("fn require_pair(", 1)[0]
    assert "stop_insert(&path, &ReportableStopStore(proof), raw)" in stop
    assert "ReportableStop" in stop
    assert "stop_locked(&GATE" in stop
    assert "if result == Err(StopWriteError::Uncertain) { *guard = true; }" in journal
    assert "if state(dir)? != State::Present" in journal
    assert journal.count("dir(&require_unreleased_pair()?, slot)") == 2
    stage = journal.split("fn set_state(", 1)[1].split("trait Store", 1)[0]
    assert stage.index("f.sync_all()") < stage.index("File::open(dir)") < stage.index("fs::rename")
    status = (SRC / "lib.rs").read_text().split("fn update_recovery_status()", 1)[1].split("#[tauri::command]", 1)[0]
    assert status.index("credential_change_gate()") < status.index("android_update_install_journal::load()")
    assert "blocked: true" in status
    save = (SRC / "android_update_install_journal.rs").read_text().split("pub(crate) fn save(", 1)[1].split("#[cfg(test)]", 1)[0]
    assert "android_update_recovery::load_pending()?" in save
    assert "verify_hold_binding(p, &hold)?" in save


def test_android_initialization_ui_leaves_native_proof_and_secrets_in_rust():
    ui = (ROOT / "public/index.html").read_text()
    lib = (SRC / "lib.rs").read_text()
    handler = ui.split("initializeUpdateJournals.addEventListener('click'", 1)[1]
    handler = handler.split("document.getElementById('inspectUpdateHold')", 1)[0]
    assert "invoke('initialize_update_journals',{server:target.server,workerId:target.workerId})" in handler
    assert handler.index("connectionIsCurrent(target)") < handler.index("Dzienniki są już zainicjalizowane")
    assert "refreshUpdateRecoveryStatus()" in handler
    native = lib.split("async fn initialize_update_journals(", 1)[1].split("// Recovery is read-only", 1)[0]
    assert "server: String, worker_id: String" in native
    assert '#[cfg(not(target_os = "android"))]' in native
    assert native.index("generation_active()") < native.index("JournalBaseline::inspect()")
    assert native.index("JournalBaseline::inspect()") < native.index("reconcile_journal_initialization")
    assert "release_update(" not in native
    assert "initialize_update_journals" in lib.split("tauri::generate_handler![", 1)[1]

def test_native_stop_delete_requires_receipt_and_durable_cas():
    journal = (SRC / "credential_journal.rs").read_text()
    vault = (SRC / "credential_vault.rs").read_text()
    native = (SRC / "android_worker_token_store.rs").read_text()
    outbox = (SRC / "android_native_stop_outbox.rs").read_text()
    kotlin = (ROOT / "android/WorkerCredentialVault.kt").read_text()
    generic = kotlin.split("fun journalDelete(", 1)[1].split("fun journalDeleteNativeStop(", 1)[0]
    assert 'require(slot != "native-stop-v1")' in generic
    bridge = native.split("pub(crate) fn stop_delete(", 1)[1].split("fn journal_mutate_inner", 1)[0]
    assert "VerifiedStopReceipt" in bridge
    assert bridge.index("receipt.deletion_binding(raw)") < bridge.index('"journalDeleteNativeStop"')
    assert '(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;)V' in bridge
    assert 'matches!(method, "journalInsert" | "journalDelete")' in native
    assert "native::stop_delete(receipt, raw)" in vault
    assert "native_stop_delete(raw, receipt)" in outbox
    entry = journal.split("pub(crate) fn native_stop_delete(", 1)[1].split("pub(crate) fn native_stop_read", 1)[0]
    assert entry.index("stop_locked(&GATE") < entry.index("stop_compare_delete(")
    assert "ReceiptStore(receipt)" in entry
    assert "credential_vault::journals::stop_delete(self.0, raw)" in journal
    cas = kotlin.split("fun journalDeleteNativeStop(", 1)[1]
    for guard in ('"STOP2\\n"', '"stop-delete.intent"', '"stop-delete.stage"',
                  '"state.stage"', 'binding.substring(0, 64) == digest(expected)',
                  'persisted.substring(0, 64) == binding.substring(0, 64)',
                  'persisted.substring(128) == digest(persisted.substring(0, 128))',
                  'check(journalLoad(context, name) == expected)'):
        assert cas.index(guard) < cas.index(".edit().remove(name).commit()")
    assert cas.index("uncertain = true") < cas.index(".commit()") < cas.index("check(!prefs.contains(name))") < cas.index("uncertain = false")
    assert "@Synchronized" in kotlin.split("fun journalDeleteNativeStop", 1)[0].rsplit("fun journalDelete(", 1)[1]
    assert "journalDeleteNativeStop" not in (SRC / "lib.rs").read_text()


def test_interrupted_install_has_one_installer_and_preserves_fail_closed_boundaries():
    lib = (SRC / "lib.rs").read_text()
    coordinator = (SRC / "android_update_coordinator.rs").read_text()
    hold = (SRC / "android_update_recovery.rs").read_text()
    install_journal = (SRC / "android_update_install_journal.rs").read_text()
    backend = (ROOT.parent / "worker_backend.py").read_text()
    ui = (ROOT / "public/index.html").read_text()
    install = lib.split("async fn install_downloaded_worker_apk(", 1)[1].split(
        "// Caller holds the generation permit", 1)[0]
    assert "const INTERRUPTED_UPDATE_ENABLED: bool = false;" in coordinator
    assert "INTERRUPTED_UPDATE_ENABLED = False" in backend
    assert 'os.environ.get("ARENA_AUTH_ORIGIN", "")' in backend
    assert 'require_existing=mode == "interrupted-check"' in backend
    reserve = coordinator.split("pub(crate) async fn reserve(\n", 1)[1].split(
        "pub(crate) async fn recheck(", 1)[0]
    assert reserve.index("save_pending(&pending)?") < reserve.index("request_receipt(&pending, false).await?")
    request_receipt = coordinator.split("async fn request_receipt(", 1)[1].split(
        "pub(crate) async fn reserve(", 1)[0]
    assert "load_pending()?.as_ref() != Some(pending)" in request_receipt
    assert "generation != op.credential_generation" in request_receipt
    assert "check_only = true" in request_receipt
    assert install.count("stage_verified_apk_session(") == 1
    assert install.count("commit_staged_session(") == 1
    assert install.index("acquire_local_operation()?") < install.index("begin_exclusive_update()?")
    assert install.index("inspect_pinned_apk(") < install.index("reserve_interrupted_update(")
    assert install.index("reserve_interrupted_update(") < install.index("stage_verified_apk_session(")
    assert install.index("stage_verified_apk_session(") < install.index("android_update_install_journal::save(&journal)?")
    assert install.index("android_update_install_journal::save(&journal)?") < install.index("recheck_interrupted_update(")
    assert install.index("recheck_interrupted_update(") < install.index("verify_hold_binding(&journal, &pending)?")
    assert install.index("verify_hold_binding(&journal, &pending)?") < install.index("commit_staged_session(")
    assert "first.same_receipt(&checked)" in install
    assert "first.require_current(&pending)?" in install
    assert 'skip_serializing_if = "Option::is_none"' in hold
    assert 'skip_serializing_if = "Option::is_none"' in install_journal
    assert "credential_generation" in hold and "interrupted_hold_sha256" in install_journal
    recovery = lib.split("async fn reconcile_installed_worker_update()", 1)[1].split(
        "// Fail closed: a missing coordinator confirmation", 1)[0]
    assert recovery.index("verify_hold_binding(&journal, &pending)?") < recovery.index("release_update(")
    assert "generation != op.credential_generation" in recovery
    assert "hold_token" not in ui and "interrupted-reserve" not in ui
    assert "confirmUpdateAction(installApkButton," in ui
