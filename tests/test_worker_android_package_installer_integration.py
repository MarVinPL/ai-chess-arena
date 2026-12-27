"""Native Android installer integration checks (Android CI compiles the real code)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI = (ROOT / "remote_worker_gui/public/index.html").read_text(encoding="utf-8")
LIB = (ROOT / "remote_worker_gui/src-tauri/src/lib.rs").read_text(encoding="utf-8")
RECEIVER = (ROOT / "remote_worker_gui/android/WorkerInstallStatusReceiver.kt").read_text(encoding="utf-8")
INJECTOR = (ROOT / "remote_worker_gui/android/inject_package_installer.py").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github/workflows/android-worker-apk.yml").read_text(encoding="utf-8")
INSTALLER = (ROOT / "remote_worker_gui/src-tauri/src/android_update_package_installer.rs").read_text(encoding="utf-8")


def test_real_android_commit_and_explicit_receiver_are_built():
    assert '"commit"' in INSTALLER
    assert '"getBroadcast"' in INSTALLER
    assert "FLAG_MUTABLE" in INSTALLER
    assert 'class WorkerInstallStatusReceiver : BroadcastReceiver()' in RECEIVER
    assert 'PackageInstaller.STATUS_PENDING_USER_ACTION' in RECEIVER
    assert 'confirmation.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)' in RECEIVER
    assert '.commit()' in RECEIVER
    assert 'receiver.set(A + "exported", "false")' in INJECTOR
    assert '"android.permission.REQUEST_INSTALL_PACKAGES"' in INJECTOR
    assert '"android.permission.ACCESS_NETWORK_STATE"' in INJECTOR
    assert "python3 android/inject_package_installer.py" in WORKFLOW
    assert WORKFLOW.index("python3 android/inject_package_installer.py") < WORKFLOW.index("python3 ../scripts/retry_http_429.py npx --no-install tauri android build --apk --target aarch64 --ci\n")


def test_native_rust_coordinates_install_with_journal_and_os_version():
    assert 'async fn install_downloaded_worker_apk(' in LIB
    assert 'async fn reconcile_installed_worker_update()' in LIB
    assert "fn inspect_android_install_result()" in LIB
    assert "android_update_coordinator::reserve_update(" in LIB
    assert "android_update_install_journal::save(&journal)" in LIB
    assert LIB.index("android_update_install_journal::save(&journal)") < LIB.index("commit_staged_session(session_id)")
    assert "inspect_installed_worker_identity()" in LIB
    assert "installed_update_matches_journal(" in LIB
    assert "android_update_coordinator::release_update(" in LIB


def test_user_visible_install_button_is_real_command_not_fake_success():
    assert 'id="installWorkerApk"' in GUI
    assert "invoke('install_downloaded_worker_apk'" in GUI
    assert "invoke('reconcile_installed_worker_update')" in GUI
    assert "installApkButton.disabled=true" in GUI
    assert "identity.installer_permission===true" in GUI
    assert 'Przekazano APK do instalatora Android' in GUI
    assert 'instalacja' in GUI.lower()


def test_recovery_requires_consistent_os_evidence_and_never_adopts_an_orphan():
    recovery = LIB.split("async fn reconcile_installed_worker_update()", 1)[1].split(
        "// Fail closed: a missing coordinator confirmation", 1)[0]
    assert "recover_install_release()?" in recovery
    assert "collect(None)?" in recovery
    assert "evidence.no_pending_install(false)" in recovery
    assert 'let Some(intent) = &pending.session_intent else { return Ok("not_confirmed"); };' in recovery
    assert recovery.count("collect(Some(&journal))?") == 2
    assert "Outcome::InstalledCandidate" in recovery and "Outcome::FailedCandidate" in recovery
    assert "installed_update_matches_journal(" in recovery
    assert "verify_hold_binding(&journal, &pending)?" in recovery
    assert "generation != op.credential_generation" in recovery
    assert "load_pending()?.as_ref() != Some(&pending)" in recovery
    assert "load()?.as_ref() != Some(&journal)" in recovery
    assert recovery.index("if latest != evidence") < recovery.index("release_update(")
    assert "generation != intent.credential_generation" in recovery
    assert recovery.count("release_update(") == 1
    assert recovery.index("release_update(") < recovery.index("record_install_release(")
    for forbidden in ("commit_staged_session(", "stage_verified_apk_session(",
                      '"abandon"', "abandon_session(", "reserve_update("):
        assert forbidden not in recovery
    install = LIB.split("async fn install_downloaded_worker_apk(", 1)[1].split(
        "// Caller holds the generation permit", 1)[0]
    assert install.index("observe_own_session()?") < install.index("reserve_interrupted_update(")
    assert install.index("observe_own_session()?") < install.index("reserve_update(")


def test_precommit_intent_is_durable_before_create_and_id_before_apk_write():
    install = LIB.split("async fn install_downloaded_worker_apk(", 1)[1].split("// Caller holds the generation permit", 1)[0]
    stage = INSTALLER.split("pub(crate) fn stage_verified_apk_session(", 1)[1].split("pub(crate) fn abandon_precommit_session(", 1)[0]
    assert install.index("creation_baseline(previous)?") < install.index("reserve_interrupted_update(")
    assert install.index("SessionIntent {") < install.index("reserve_update(")
    assert install.index("pending.session_intent.as_ref() != Some(&intent)") < install.index("stage_verified_apk_session(")
    assert "PendingInstall::for_intent(" in install
    assert "android_update_install_journal::save(&journal)?" in install
    assert stage.index("load_pending()?.as_ref() != Some(hold)") < stage.index('"createSession"')
    assert stage.index('"setReferrerUri"') < stage.index('"createSession"')
    assert stage.index('"createSession"') < stage.index("on_created(id)?") < stage.index('"openWrite"')
    assert stage.index("load()?.as_ref() != Some(&journal)") < stage.index('"openWrite"')
    assert "journal.cancellation_only()" in stage
    assert '"abandon"' not in stage and '"commit"' not in stage
    commit = INSTALLER.split("pub(crate) fn commit_staged_session(", 1)[1].split("pub(crate) fn read_session_result(", 1)[0]
    assert commit.index("journal.cancellation_only()") < commit.index('"commit"')
    assert "observe_own_session_details_for_referrer" in commit


def test_recovery_only_abandons_after_exact_cancellation_record():
    recovery = LIB.split("async fn reconcile_installed_worker_update()", 1)[1].split("// Fail closed: a missing coordinator confirmation", 1)[0]
    assert recovery.index("PrecommitAction::RecordCancellation(id)") < recovery.index("android_update_install_journal::save(&journal)?")
    assert recovery.index("android_update_install_journal::save(&journal)?") < recovery.index("abandon_precommit_session(")
    assert recovery.index("PrecommitAction::Release") < recovery.index("release_update(")
    assert recovery.index("if latest != evidence") < recovery.index("release_update(")
    abandon = INSTALLER.split("pub(crate) fn abandon_precommit_session(", 1)[1].split("pub(crate) fn commit_staged_session(", 1)[0]
    for gate in ("!journal.cancellation_only()", "verify_hold_binding(journal, hold)?", "load()?.as_ref() != Some(journal)", "PrecommitAction::Abandon(id)"):
        assert abandon.index(gate) < abandon.index('"abandon"')
    assert abandon.count('"abandon"') == 1
    assert '"commit"' not in abandon and '"createSession"' not in abandon


def test_running_target_version_settles_the_update_and_blocks_a_second_attempt():
    recovery = LIB.split("async fn reconcile_installed_worker_update()", 1)[1].split(
        "// Fail closed: a missing coordinator confirmation", 1)[0]
    # Every path (no journal, cancellation record, ordinary journal) accepts the
    # installed version; the token is still released by Arena, never locally.
    assert recovery.count(".target_reached(") == 3
    assert recovery.index("latest.target_reached(previous, target)") < recovery.index("release_update(")
    abandon = INSTALLER.split("pub(crate) fn abandon_superseded_session(", 1)[1].split("\n}\n", 1)[0]
    assert abandon.index("long_version_code < target_version_code") < abandon.index('"abandon"')
    assert abandon.index("!= Some(session_id)") < abandon.index('"abandon"')
    download = LIB.split("async fn download_worker_apk(", 1)[1].split("\n}\n", 1)[0]
    refusal = download.index("Poprzednia aktualizacja czeka na dokończenie")
    assert download.index("load_pending()") < refusal < download.index("stage_candidate(")
