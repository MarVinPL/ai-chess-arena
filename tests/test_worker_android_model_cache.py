"""Issue #295: Android GGUF cache safety contract until native E2E is available."""
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
CACHE = (BASE / "remote_worker_gui/src-tauri/src/android_model_cache.rs").read_text()
LIB = (BASE / "remote_worker_gui/src-tauri/src/lib.rs").read_text()


def test_gguf_cache_is_content_addressed_and_private():
    assert 'format!("{digest}.gguf")' in CACHE
    assert 'valid_digest(digest)' in CACHE
    assert 'fs::symlink_metadata(root)' in CACHE
    assert 'meta.file_type().is_file()' in CACHE
    assert 'file_type().is_dir()' in CACHE
    assert 'mod android_model_cache;' in LIB


def test_download_staging_never_publishes_unverified_bytes():
    assert 'create_new(true)' in CACHE
    assert 'format!("{digest}.gguf.partial")' in CACHE
    assert 'verify_model(&mut check, size, digest)' in CACHE
    assert 'fs::rename(&partial, &target)' in CACHE
    assert 'fs::remove_file(&partial)' in CACHE
    assert 'file.sync_all()' in CACHE
    assert 'prefix == *b"GGUF"' in CACHE


def test_cleanup_must_be_explicit_and_never_recursive():
    assert 'active_reference: bool, preserve_cache: bool' in CACHE
    assert 'if active_reference || preserve_cache { return Ok(false); }' in CACHE
    assert 'fs::remove_file(target)' in CACHE
    assert 'remove_dir_all' not in CACHE
    assert 'std::process::Command' not in CACHE
    assert '127.0.0.1' not in CACHE
    assert 'ARENA_PHONE_INFERENCE_ENABLED' not in CACHE


def test_cache_is_not_dispatched_or_exposed_to_untrusted_js():
    assert 'mod android_model_cache;' in LIB
    assert 'stage_verified_model(' not in LIB
    assert 'retire_model(' not in LIB
    assert 'download_model' not in LIB


def test_disk_reservation_is_lru_and_never_deletes_during_planning():
    assert 'pub(crate) const DEFAULT_FREE_RESERVE_BYTES: u64 = 10 * 1024 * 1024 * 1024' in CACHE
    assert 'fn plan_storage_reclamation(' in CACHE
    assert 'incoming_bytes.checked_add(reserve_bytes)' in CACHE
    assert '.filter(|entry| !entry.in_use && !entry.preserve)' in CACHE
    assert '!entry.in_use && !entry.preserve' in CACHE
    assert 'a.last_used_ms.cmp(&b.last_used_ms)' in CACHE
    planner = CACHE.split('fn plan_storage_reclamation(', 1)[1].split(
        '/// Write a previously approved transfer', 1
    )[0]
    assert 'fs::remove_file' not in planner
    assert 'still_missing_bytes: shortage.saturating_sub(reclaimed)' in planner
    assert 'seen.insert(&entry.digest)' in planner


def test_android_reads_private_partition_without_user_selected_path():
    assert 'fn android_private_free_bytes() -> Result<u64, String>' in CACHE
    assert 'getFilesDir' in CACHE
    assert 'getUsableSpace' in CACHE
    block = CACHE.split('fn android_private_free_bytes()', 1)[1].split(
        '/// Planning is pure:', 1
    )[0]
    assert 'crate::jni_bridge::with_context(' in block
    assert 'if usable < 0' in block
    assert 'std::env::' not in block
    assert 'getExternalStorage' not in block
    assert 'remove_file' not in block


def test_approved_hf_metadata_and_private_download_are_not_exposed_to_js():
    source = (BASE / "remote_worker_gui/src-tauri/src/android_model_source.rs").read_text()
    downloader = (BASE / "remote_worker_gui/src-tauri/src/android_model_download.rs").read_text()
    assert 'mod android_model_source;' in LIB
    assert 'mod android_model_download;' in LIB
    assert 'sha256: String' in source and 'size_bytes: u64' in source
    assert 'source_url: String' in source
    assert 'url.host_str() != Some("huggingface.co")' in source
    assert 'segments[3].len() != 40' in source
    assert 'url.scheme() != "https"' in source
    assert 'validate_model_source(approved)?' in downloader
    assert 'redirect::Policy::custom' in downloader
    assert 'file.sync_all()' in downloader
    assert 'verify_model(&mut check, approved.size_bytes, &approved.sha256)' in downloader
    assert 'fs::rename(&partial, &target)' in downloader
    assert 'free_space()? < needed' in downloader
    assert 'free_space()? < reserve_bytes' in downloader
    assert 'active_reference' in CACHE
    assert 'pub(crate) async fn download_approved_model' in downloader
    assert 'download_approved_model(' not in LIB
    assert 'download_model' not in LIB


def test_recover_stale_partial_only_after_trusted_stop_and_without_js_ipc():
    transport = (BASE / "remote_worker_gui/src-tauri/src/android_model_download.rs").read_text()
    assert 'fn reconcile_partial_after_restart(' in transport
    assert 'previous_execution_stopped_verified: bool' in transport
    assert 'if active_reference || !previous_execution_stopped_verified' in transport
    assert 'fs::symlink_metadata(&partial)' in transport
    assert 'meta.file_type().is_file()' in transport
    recovery = transport.split('fn reconcile_partial_after_restart(', 1)[1].split(
        'fn allowed_redirect(', 1
    )[0]
    assert 'fs::remove_file(&partial)' in recovery
    assert 'remove_dir_all' not in recovery
    assert 'std::process::Command' not in recovery
    assert 'reconcile_partial_after_restart(' not in LIB


def test_quic_bridge_is_private_and_packaged():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    injector = (BASE / "remote_worker_gui/android/inject_package_installer.py").read_text()
    rust = (BASE / "remote_worker_gui/src-tauri/src/android_model_quic.rs").read_text()
    assert ".setEnableQuic(true)" in bridge
    assert ".setEnableHttp2(true)" in bridge
    assert 'return "download-manager"' in bridge and 'protocol != "download-manager"' in rust
    assert "WorkerQuicTransport.kt" in injector
    assert "shutil.copyfile(QUIC_SOURCE" in injector
    assert "getClassLoader" in rust and "loadClass" in rust
    assert "verify_model(&mut file, approved.size_bytes, &approved.sha256)" in rust
    assert "download_verified_gguf_via_http3(" not in LIB
    assert "#[tauri::command]" not in rust


def test_publication_follows_verification_and_a_fresh_lease():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    transfer = bridge.split("fun downloadApproved(", 1)[1]
    move = transfer.index("Files.move")
    for guard in ("actual != sha256", "received != expectedBytes", "byteArrayOf(71, 71, 85, 70)",
                  "stream.fd.sync()", "awaitForeground()"):
        assert transfer.index(guard) < move, guard
    assert "StandardCopyOption.ATOMIC_MOVE" in transfer
    assert "LinkOption.NOFOLLOW_LINKS" in transfer


def test_saving_the_model_waits_for_the_screen_only_without_background_work():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    wait = bridge.split("private fun awaitForeground()", 1)[1].split("/**", 1)[0]
    assert wait.index("while (true)") < wait.index("if (WorkerBackground.isRunning()) return") < wait.index("Thread.sleep")


def test_a_refused_transfer_reports_the_real_reason():
    rust = (BASE / "remote_worker_gui/src-tauri/src/android_model_quic.rs").read_text()
    failure = rust.split("fn transfer_failure(", 1)[1].split("\n}", 1)[0]
    # The pending Java exception is cleared first in every case.
    assert failure.index("exception_catch()") < failure.index("REFUSAL") < failure.index("match caught")


def test_background_download_is_wifi_only_and_resumes_the_same_file():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    fetch = bridge.split("private fun fetchInBackground(", 1)[1].split("private fun awaitForeground", 1)[0]
    assert "setAllowedOverMetered(false)" in fetch and "isActiveNetworkMetered" in fetch
    assert fetch.index("manager.query(DownloadManager.Query())") < fetch.index("manager.enqueue(")
    assert "Math.multiplyExact(expectedBytes, if (shared) 1L else 2L)" in fetch


def test_http3_requires_native_lease_throughout_transfer():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    rust = (BASE / "remote_worker_gui/src-tauri/src/android_model_quic.rs").read_text()
    transfer = bridge.split("fun downloadApproved(", 1)[1]
    assert "private external fun nativePreparationAllowed(force: Boolean): Boolean" in bridge
    assert 'jni::jni_str!("(Z)Z")' in rust
    assert "force: jni::sys::jboolean" in rust
    assert "check(nativePreparationAllowed(force))" in bridge
    # The check after the transfer is just as strict, only its message differs.
    after = bridge.split("private fun requirePreparationAfterTransfer()", 1)[1].split("private fun ", 1)[0]
    assert "check(nativePreparationAllowed(true))" in after
    assert transfer.count("requirePreparation(true)") == 1
    assert transfer.count("requirePreparationAfterTransfer()") == 1
    assert transfer.index("requirePreparation(true)") < transfer.index("busy.compareAndSet")
    # Checked before and after the background transfer, never during it: the hold
    # must survive the app being in the background.
    assert "requirePreparation" not in bridge.split("private fun fetchInBackground(", 1)[1].split("fun downloadApproved(", 1)[0]
    assert transfer.rsplit("requirePreparationAfterTransfer()", 1)[1].lstrip().startswith("java.nio.file.Files.move(")
    assert "register_native_methods" in rust
    assert 'let _gate = crate::android_model_runtime_guard::begin_exclusive_update()?' in rust
    assert "if sdk >= 34" in rust
    assert "download_verified_gguf_via_http3(approved, check.clone(), reserve_bytes)?" in rust
    # The same immutable operator reserve reaches both existing transports.
    assert "let reserve_bytes = gate.reserve()?;" in rust
    assert "i64::try_from(reserve_bytes)" in rust
    assert "&root, approved, reserve_bytes," in rust
    assert "gate.verify(operation, force)" in rust
    assert "DEFAULT_FREE_RESERVE_BYTES" not in rust
    assert "download_with_controlled_fallback(" not in LIB

def test_cache_observation_uses_existing_mutation_and_verification_boundaries():
    src = BASE / "remote_worker_gui/src-tauri/src"
    obs = (src / "android_cache_observation.rs").read_text()
    guard = (src / "android_model_runtime_guard.rs").read_text()
    transfer = (src / "android_model_download.rs").read_text()
    quic = (src / "android_model_quic.rs").read_text()
    assert "const VALID_MS: u64 = 15_000" in obs
    assert "latest: Option<Slot>" in obs
    assert "state.invalidate();" in obs
    assert "crate::android_cache_observation::begin_mutation()" in guard
    assert "crate::android_cache_observation::invalidate()" in guard
    assert "crate::android_cache_observation::begin_mutation()" in transfer
    assert "crate::android_cache_observation::begin_mutation()" in CACHE
    assert transfer.split("fn reconcile_partial_after_restart(", 1)[1].split("fn verify_partial_absent(", 1)[0].index("TransferGuard::new()?") < transfer.split("fn reconcile_partial_after_restart(", 1)[1].split("fn verify_partial_absent(", 1)[0].index("fs::remove_file")
    joined = quic.split("pub(crate) async fn download_reserved_preparation", 1)[1].split("pub(crate) fn probe_protocol", 1)[0]
    assert joined.index("begin_exclusive_update()?") < joined.index("download_with_controlled_fallback(")
    assert joined.index("after_joined_success(") < joined.rindex("?(true, disk)?") < joined.index("observation.publish(_gate.cache_mutation())")
    assert "android_cache_observation::latest(" not in LIB
    runtime = (src / "android_runtime_observation.rs").read_text()
    reader = runtime.split("pub(crate) fn read_runtime_snapshot(",1)[1].split("#[cfg(all(test, unix))]",1)[0]
    assert reader.count("android_cache_observation::latest(&root)")==1
    assert "attach_cache_observation(" in reader
    assert runtime.count("android_cache_observation::latest(")==1
    read = obs.split("fn read_at(", 1)[1].split("pub(crate) struct Mutation", 1)[0]
    assert "verify_model(" not in read and "File::open(" not in read
    assert "s.mutations != 0" in read and "s.generation != old.observation.cache_generation" in read
    assert "release_reservation(" not in obs
    assert "libc::IN_NONBLOCK | libc::IN_CLOEXEC" in obs
    assert "libc::IN_MODIFY" in obs and "libc::EAGAIN" in obs
    assert "libc::IN_ONESHOT" in obs
    assert "slot.watch.quiet()" in read and "s.latest.as_ref()?.watch.quiet()" in read


def test_model_download_follows_hugging_face_cdn_and_clears_killed_transfer():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    rust = (BASE / "remote_worker_gui/src-tauri/src/android_model_download.rs").read_text()
    quic = (BASE / "remote_worker_gui/src-tauri/src/android_model_quic.rs").read_text()
    assert 'host.endsWith(".hf.co")' in bridge and 'host.ends_with(".hf.co")' in rust
    transfer = bridge.split("fun downloadApproved(", 1)[1]
    assert (transfer.index("busy.compareAndSet") < transfer.index("pending.delete()")
            < transfer.index("pending.createNewFile()"))
    assert "env.exception_catch()" in quic


def test_stale_private_partial_is_removed_before_the_shared_folder_branch():
    # #984: Rust refuses the model while the leftover of a killed process exists.
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    transfer = bridge.split("fun downloadApproved(", 1)[1]
    assert (transfer.index("busy.compareAndSet") < transfer.index("pending.delete()")
            < transfer.index("return downloadShared("))


def test_shared_model_folder_is_verified_and_loaded_from_the_descriptor():
    bridge = (BASE / "remote_worker_gui/android/WorkerQuicTransport.kt").read_text()
    shared = bridge.split("private fun downloadShared(", 1)[1].split("private fun downloadTitle(", 1)[0]
    assert "actual != sha256" in shared
    # A file downloaded by the other app is never removed by a failed check.
    assert "if (id >= 0) manager(context).remove(id)" in shared
    src = BASE / "remote_worker_gui/src-tauri/src"
    assert "arena_llama_model_open_fd" in (src / "android_llama_runtime.rs").read_text()
    guard = (src / "android_model_runtime_guard.rs").read_text()
    assert guard.index("open_cached(root, digest)") < guard.index("verify_model_cancellable(&mut file")


def test_prepared_model_size_is_not_read_from_the_private_path():
    lib = (BASE / "remote_worker_gui/src-tauri/src/lib.rs").read_text()
    # A model in the shared folder has no file at the private path (#959).
    assert 'symlink_metadata(&path).map_err(|_| "Brak pliku GGUF")' not in lib
    assert lib.count("android_model_cache::cached_size(") == 2
    quic = (BASE / "remote_worker_gui/src-tauri/src/android_model_quic.rs").read_text()
    body = quic.split("async fn download_with_controlled_fallback", 1)[1]
    assert body.index('"cache".into()') < body.index("if sdk >= 34")
