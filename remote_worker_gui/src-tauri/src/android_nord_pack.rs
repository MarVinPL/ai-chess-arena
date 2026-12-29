//! Issue #841, local in-app experiment: download the pinned Qwen4-35B-A3B r13
//! text pack straight from Hugging Face into app-private storage and run the
//! nord adapter locally on five fixed chess positions.
//!
//! The engine ships in every Android build but stays off until the person
//! turns it on in the app (#861, `enabled_in`); until then every command
//! answers "wyłączony". The test app built with `ARENA_EXPERIMENTAL_NORD=1`
//! (`test_build`) has it always on. Nothing talks to the Arena: no token, no
//! reservation, no admission, no dispatch. URLs are fixed to the pinned
//! revision; the WebView cannot pass a path, URL or file name.
use crate::android_nord_engine::{PackFile, PACK_FILES, PACK_HF_REVISION};
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

const REPO: &str = "off-grid-ai/qwen4-35b-a3b-phone";
/// Kept free on the volume while downloading (Android, other apps, partials).
pub(crate) const FREE_RESERVE_BYTES: u64 = 2 * 1024 * 1024 * 1024;
static BUSY: AtomicBool = AtomicBool::new(false);
static CANCEL: AtomicBool = AtomicBool::new(false);

/// The separate test app (#841, package `…worker.nord`), built with
/// `ARENA_EXPERIMENTAL_NORD=1`: the engine is always on and the app shows only this block.
pub(crate) fn test_build() -> bool {
    option_env!("ARENA_EXPERIMENTAL_NORD") == Some("1")
}

/// Marker file, next to the pack dir, that records the person's choice to turn
/// the optional engine on (#861). Off by default; removed with the app's data.
const ENABLED_MARKER: &str = "nord-engine-enabled";

/// Stands for the whole verified pack in the list of downloaded models sent to
/// the panel: SHA-256 of "arena-nord-pack:" and `PACK_HF_REVISION`. It is not a
/// GGUF file, so the panel shows it by name; web/js/worker-commands.js has the
/// same value.
pub(crate) const PANEL_DIGEST: &str =
    "73a5284f34e6f3babcb0217f98207ec32ed93526c421a05b30faeeadb5cb20ef";

pub(crate) fn enabled_in(settings_dir: &Path) -> bool {
    test_build() || fs::symlink_metadata(settings_dir.join(ENABLED_MARKER)).map(|m| m.is_file()).unwrap_or(false)
}

pub(crate) fn require_enabled_in(settings_dir: &Path) -> Result<(), String> {
    if enabled_in(settings_dir) { Ok(()) } else { Err("Silnik Qwen4/nord jest wyłączony. Włącz go w aplikacji.".into()) }
}

/// Turn the optional engine on or off. Turning it off keeps the downloaded
/// pack (the person removes it with "Usuń model"), but not during an operation.
pub(crate) fn set_enabled_in(settings_dir: &Path, on: bool) -> Result<(), String> {
    if test_build() { return Err("W aplikacji testowej silnik jest zawsze włączony".into()); }
    if !on && busy() { return Err("Najpierw przerwij pobieranie lub test".into()); }
    let marker = settings_dir.join(ENABLED_MARKER);
    if on {
        fs::create_dir_all(settings_dir).map_err(|_| "Nie można zapisać ustawienia".to_string())?;
        fs::write(&marker, b"1").map_err(|_| "Nie można zapisać ustawienia".to_string())
    } else {
        match fs::remove_file(&marker) {
            Ok(()) => Ok(()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(_) => Err("Nie można zapisać ustawienia".into()),
        }
    }
}

pub(crate) fn file_url(f: &PackFile) -> String {
    format!("https://huggingface.co/{REPO}/resolve/{PACK_HF_REVISION}/{}", f.name)
}

fn ok_marker(root: &Path, f: &PackFile) -> PathBuf { root.join(format!("{}.ok", f.name)) }
fn partial(root: &Path, f: &PackFile) -> PathBuf { root.join(format!("{}.partial", f.name)) }

/// A file counts as ready only with exact size AND a marker holding its
/// SHA-256 written after a full verification.
fn is_verified(root: &Path, f: &PackFile) -> bool {
    let size_ok = fs::symlink_metadata(root.join(f.name))
        .map(|m| m.file_type().is_file() && m.len() == f.size).unwrap_or(false);
    size_ok && fs::read_to_string(ok_marker(root, f)).map(|s| s.trim() == f.sha256).unwrap_or(false)
}

fn on_disk(root: &Path, f: &PackFile) -> u64 {
    if is_verified(root, f) { return f.size; }
    fs::symlink_metadata(partial(root, f)).ok().filter(|m| m.file_type().is_file())
        .map(|m| m.len().min(f.size)).unwrap_or(0)
}

pub(crate) fn total_bytes() -> u64 { PACK_FILES.iter().map(|f| f.size).sum() }

#[derive(Debug, PartialEq)]
pub(crate) struct PackStatus { pub(crate) verified_files: usize, pub(crate) downloaded: u64, pub(crate) total: u64 }

pub(crate) fn status(root: &Path) -> PackStatus {
    PackStatus {
        verified_files: PACK_FILES.iter().filter(|f| is_verified(root, f)).count(),
        downloaded: PACK_FILES.iter().map(|f| on_disk(root, f)).sum(),
        total: total_bytes(),
    }
}

pub(crate) fn is_complete(root: &Path) -> bool { PACK_FILES.iter().all(|f| is_verified(root, f)) }

/// Bytes still to fetch plus the reserve; compared against usable space.
pub(crate) fn space_needed(root: &Path) -> u64 {
    PACK_FILES.iter().map(|f| f.size - on_disk(root, f)).sum::<u64>() + FREE_RESERVE_BYTES
}

/// File currently being hashed and bytes hashed so far (for the UI).
static HASHING: std::sync::Mutex<Option<(String, u64)>> = std::sync::Mutex::new(None);
/// Optional observer of SHA-256 progress: (file, bytes checked, file size, time since start).
/// The Android experiment shows it as a system notification.
pub(crate) static VERIFY_HOOK: std::sync::OnceLock<fn(&str, u64, u64, std::time::Duration)> = std::sync::OnceLock::new();
fn verify_hook(name: &str, done: u64, size: u64, start: std::time::Instant) {
    if let Some(hook) = VERIFY_HOOK.get() { hook(name, done, size, start.elapsed()); }
}
fn hashing_set(v: Option<(String, u64)>) { if let Ok(mut g) = HASHING.lock() { *g = v; } }
pub(crate) fn hashing_progress(name: &str) -> Option<u64> {
    HASHING.lock().ok().and_then(|g| g.as_ref().filter(|(n, _)| n == name).map(|(_, b)| *b))
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("").trim_end_matches(".partial").to_owned();
    let mut f = File::open(path).map_err(|_| "Nie można odczytać pliku do weryfikacji".to_string())?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    let mut done = 0u64;
    let size = f.metadata().map(|m| m.len()).unwrap_or(0);
    let start = std::time::Instant::now();
    hashing_set(Some((name.clone(), 0)));
    verify_hook(&name, 0, size, start);
    struct Clear;
    impl Drop for Clear { fn drop(&mut self) { hashing_set(None); } }
    let _clear = Clear;
    loop {
        if CANCEL.load(Ordering::Acquire) { return Err("Przerwano".into()); }
        let n = f.read(&mut buf).map_err(|_| "Błąd odczytu przy weryfikacji".to_string())?;
        if n == 0 { break; }
        h.update(&buf[..n]);
        done += n as u64;
        if done % (64 << 20) < n as u64 {
            hashing_set(Some((name.clone(), done)));
            verify_hook(&name, done, size, start);
        }
    }
    verify_hook(&name, done, size, start);
    Ok(crate::hexfmt::hex(h.finalize()))
}

/// Move a fully downloaded partial into place only after SHA-256 matches.
pub(crate) fn finalize(root: &Path, f: &PackFile) -> Result<(), String> {
    let p = partial(root, f);
    let meta = fs::symlink_metadata(&p).map_err(|_| format!("Brak pliku {}", f.name))?;
    if !meta.file_type().is_file() || meta.len() != f.size { return Err(format!("Niepełny plik {}", f.name)); }
    if sha256_file(&p)? != f.sha256 {
        let _ = fs::remove_file(&p);
        return Err(format!("Niezgodny SHA-256: {} (usunięty, pobierz ponownie)", f.name));
    }
    fs::rename(&p, root.join(f.name)).map_err(|_| format!("Nie można zapisać {}", f.name))?;
    fs::write(ok_marker(root, f), f.sha256).map_err(|_| "Nie można zapisać znacznika weryfikacji".to_string())
}

pub(crate) struct Busy;
impl Drop for Busy { fn drop(&mut self) { BUSY.store(false, Ordering::Release); set_operation(""); } }
pub(crate) fn acquire() -> Result<Busy, String> {
    BUSY.compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .map(|_| { CANCEL.store(false, Ordering::Release); Busy })
        .map_err(|_| "Inna operacja Qwen4 już trwa".into())
}
/// What the running operation is doing now, for the status line: (text, since).
static OPERATION: std::sync::Mutex<Option<(String, std::time::Instant)>> = std::sync::Mutex::new(None);
pub(crate) fn set_operation(text: &str) {
    if let Ok(mut g) = OPERATION.lock() {
        *g = if text.is_empty() { None } else { Some((text.to_owned(), std::time::Instant::now())) };
    }
}
/// `(text, seconds since this step started)` of the running operation.
pub(crate) fn operation() -> Option<(String, u64)> {
    OPERATION.lock().ok().and_then(|g| g.as_ref().map(|(t, at)| (t.clone(), at.elapsed().as_secs())))
}
pub(crate) fn cancel() { CANCEL.store(true, Ordering::Release); }
/// The error only says that the person pressed "Przerwij".
pub(crate) fn interrupted(error: &str) -> bool { error.starts_with("Przerwano") }
pub(crate) fn busy() -> bool { BUSY.load(Ordering::Acquire) }

fn err_chain(e: reqwest::Error) -> String {
    let mut out = e.to_string();
    let mut src = std::error::Error::source(&e);
    while let Some(s) = src { out.push_str(": "); out.push_str(&s.to_string()); src = s.source(); }
    out
}

/// Download every missing file with HTTP Range resume, verifying each one.
/// `free_bytes` reads usable space on the same volume as `root`.
/// Retries network drops (Android cuts sockets of backgrounded apps) for up to ~1 h,
/// resuming with Range each time; space, hash and cancel errors stop at once.
pub(crate) async fn download_all(root: &Path, free_bytes: impl Fn() -> Result<u64, String>) -> Result<(), String> {
    const RETRIES: u32 = 720;
    let mut attempt = 0;
    loop {
        match download_once(root, &free_bytes).await {
            Err(e) if is_transient(&e) && attempt < RETRIES && !CANCEL.load(Ordering::Acquire) => {
                attempt += 1;
                tokio::time::sleep(std::time::Duration::from_secs(5)).await;
                if CANCEL.load(Ordering::Acquire) { return Err("Przerwano (można wznowić)".into()); }
            }
            other => return other,
        }
    }
}

fn is_transient(e: &str) -> bool {
    e.starts_with("Nie udało się pobrać ") || e.starts_with("Przerwane pobieranie ")
        || e.starts_with("Serwer zwrócił 5") || e.starts_with("Serwer zwrócił 429")
}

async fn download_once(root: &Path, free_bytes: &impl Fn() -> Result<u64, String>) -> Result<(), String> {
    use reqwest::{redirect, header};
    // Hugging Face serves large files from its own CDN hosts (*.hf.co), which change over time.
    fn allowed_redirect(u: &reqwest::Url) -> bool {
        u.scheme() == "https" && u.port().is_none() && u.username().is_empty() && u.password().is_none()
            && u.host_str().is_some_and(|h| h == "huggingface.co" || h.ends_with(".huggingface.co") || h == "hf.co" || h.ends_with(".hf.co"))
    }
    fs::create_dir_all(root).map_err(|_| "Nie można utworzyć katalogu modelu".to_string())?;
    if free_bytes()? < space_needed(root) {
        return Err(format!("Za mało miejsca: potrzeba ok. {:.1} GB wolnego", space_needed(root) as f64 / 1e9));
    }
    let client = crate::tls::client_builder()
        .redirect(redirect::Policy::custom(|a| if a.previous().len() >= 3 || !allowed_redirect(a.url()) { a.stop() } else { a.follow() }))
        .connect_timeout(std::time::Duration::from_secs(15))
        .build().map_err(|_| "Nie można skonfigurować pobierania".to_string())?;
    for f in PACK_FILES {
        if is_verified(root, f) { continue; }
        let p = partial(root, f);
        if fs::symlink_metadata(&p).map(|m| !m.file_type().is_file()).unwrap_or(false) {
            return Err("Nieprawidłowy plik tymczasowy".into());
        }
        let mut have = on_disk(root, f);
        if have < f.size {
            let mut req = client.get(file_url(f)).header(header::USER_AGENT, "ai-chess-arena-worker-nord-experiment");
            if have > 0 { req = req.header(header::RANGE, format!("bytes={have}-")); }
            let mut resp = req.send().await.map_err(|e| format!("Nie udało się pobrać {}: {}", f.name, err_chain(e.without_url())))?;
            if !allowed_redirect(resp.url()) { return Err(format!("Niezaufany adres pobierania: {}", resp.url().host_str().unwrap_or("?"))); }
            match resp.status().as_u16() {
                206 if have > 0 => {}
                200 => { have = 0; }
                s => {
                    let to = resp.headers().get(header::LOCATION).and_then(|v| v.to_str().ok())
                        .and_then(|v| reqwest::Url::parse(v).ok()).and_then(|u| u.host_str().map(str::to_owned));
                    return Err(match to {
                        Some(h) => format!("Serwer zwrócił {s} dla {} (przekierowanie na {h})", f.name),
                        None => format!("Serwer zwrócił {s} dla {}", f.name),
                    });
                }
            }
            let mut out = OpenOptions::new().create(true).write(true).append(have > 0).truncate(have == 0)
                .open(&p).map_err(|_| "Nie można zapisać pliku tymczasowego".to_string())?;
            let mut since_check = 0u64;
            while let Some(chunk) = resp.chunk().await.map_err(|e| format!("Przerwane pobieranie {} (wznów): {}", f.name, err_chain(e.without_url())))? {
                if CANCEL.load(Ordering::Acquire) { return Err("Przerwano (można wznowić)".into()); }
                have += chunk.len() as u64;
                if have > f.size { let _ = fs::remove_file(&p); return Err(format!("{} większy niż oczekiwano", f.name)); }
                out.write_all(&chunk).map_err(|_| "Błąd zapisu (brak miejsca?)".to_string())?;
                since_check += chunk.len() as u64;
                if since_check > 256 << 20 {
                    since_check = 0;
                    if free_bytes()? < FREE_RESERVE_BYTES { return Err("Kończy się miejsce na telefonie".into()); }
                }
            }
            out.sync_all().map_err(|_| "Błąd zapisu na dysk".to_string())?;
        }
        finalize(root, f)?;
    }
    Ok(())
}

/// Android system DownloadManager, abstracted so the orchestration is testable.
pub(crate) trait SystemDownloads {
    /// Enqueue `url` into `<pack dir>/<file_name>`; returns the download id.
    fn enqueue(&self, url: &str, file_name: &str, title: &str) -> Result<i64, String>;
    /// `Some((status, bytes_so_far))` or `None` when the id is unknown.
    fn query(&self, id: i64) -> Result<Option<(i32, u64)>, String>;
    fn remove(&self, id: i64) -> Result<(), String>;
    /// DownloadManager COLUMN_REASON for a paused/failed download.
    fn reason(&self, _id: i64) -> Option<i32> { None }
}
// android.app.DownloadManager status codes.
const DM_SUCCESSFUL: i32 = 8;
const DM_FAILED: i32 = 16;

fn dm_id_path(root: &Path, f: &PackFile) -> PathBuf { root.join(format!("{}.dmid", f.name)) }
fn dm_id(root: &Path, f: &PackFile) -> Option<i64> {
    fs::read_to_string(dm_id_path(root, f)).ok().and_then(|s| s.trim().parse().ok())
}

/// Progress including bytes the system is still writing for us.
pub(crate) fn status_with(root: &Path, dm: &impl SystemDownloads) -> PackStatus {
    let mut s = status(root);
    s.downloaded = PACK_FILES.iter().map(|f| {
        if is_verified(root, f) { return f.size; }
        match dm_id(root, f).and_then(|id| dm.query(id).ok().flatten()) {
            // The system preallocates the whole file, so only its own byte count is meaningful.
            Some((DM_SUCCESSFUL, _)) => f.size,
            Some((_, b)) => b.min(f.size),
            None => on_disk(root, f),
        }
    }).sum();
    s
}

/// Per-file view for the UI.
/// state: verified | queued | downloading | paused | checking | failed | missing
pub(crate) struct FileDetail { pub(crate) name: &'static str, pub(crate) size: u64, pub(crate) bytes: u64,
    pub(crate) state: &'static str, pub(crate) checked: Option<u64>, pub(crate) reason: Option<i32> }

pub(crate) fn file_details(root: &Path, dm: &impl SystemDownloads) -> Vec<FileDetail> {
    PACK_FILES.iter().map(|f| {
        let d = |bytes: u64, state: &'static str, reason: Option<i32>| FileDetail {
            name: f.name, size: f.size, bytes: bytes.min(f.size), state, checked: hashing_progress(f.name), reason };
        if is_verified(root, f) { return d(f.size, "verified", None); }
        let id = dm_id(root, f);
        match id.and_then(|id| dm.query(id).ok().flatten()) {
            Some((DM_SUCCESSFUL, _)) => d(f.size, "checking", None),
            Some((DM_FAILED, b)) => d(b, "failed", id.and_then(|i| dm.reason(i))),
            Some((1, b)) => d(b, "queued", None),
            Some((4, b)) => d(b, "paused", id.and_then(|i| dm.reason(i))),
            Some((_, b)) => d(b, "downloading", None),
            None if hashing_progress(f.name).is_some() => d(f.size, "checking", None),
            None => d(on_disk(root, f), "missing", None),
        }
    }).collect()
}

/// One pass: verify finished files, restart failed ones, enqueue missing ones.
/// Returns Ok(true) when every file is verified.
pub(crate) fn dm_step(root: &Path, dm: &impl SystemDownloads, failures: &mut [u32]) -> Result<bool, String> {
    let mut done = true;
    for (i, f) in PACK_FILES.iter().enumerate() {
        if is_verified(root, f) { continue; }
        done = false;
        let state = match dm_id(root, f) {
            Some(id) => dm.query(id)?.map(|q| (id, q.0)),
            None => None,
        };
        match state {
            Some((_, st)) if st != DM_SUCCESSFUL && st != DM_FAILED => {}
            Some((id, DM_SUCCESSFUL)) => {
                let r = finalize(root, f);
                let _ = fs::remove_file(dm_id_path(root, f));
                let _ = dm.remove(id);
                if let Err(e) = r {
                    if CANCEL.load(Ordering::Acquire) { return Err(e); }
                    failures[i] += 1;
                    if failures[i] >= 3 { return Err(e); }
                }
            }
            other => {
                if let Some((id, _)) = other {
                    failures[i] += 1;
                    let _ = dm.remove(id);
                    if failures[i] >= 5 { let _ = fs::remove_file(dm_id_path(root, f)); return Err(format!("System nie pobrał {} (5 prób)", f.name)); }
                }
                let _ = fs::remove_file(dm_id_path(root, f));
                // A complete partial left by an earlier attempt only needs verification.
                if on_disk(root, f) == f.size { finalize(root, f)?; continue; }
                let _ = fs::remove_file(partial(root, f));
                let id = dm.enqueue(&file_url(f), &format!("{}.partial", f.name), f.name)?;
                fs::write(dm_id_path(root, f), id.to_string()).map_err(|_| "Nie można zapisać identyfikatora pobierania".to_string())?;
            }
        }
    }
    Ok(done)
}

/// Hand the pack to the system DownloadManager and wait, verifying each file.
/// The system keeps downloading when the app is in the background; pressing
/// the button again later re-attaches to the same downloads.
pub(crate) async fn download_with_system(root: &Path, dm: &impl SystemDownloads, free_bytes: impl Fn() -> Result<u64, String>) -> Result<(), String> {
    fs::create_dir_all(root).map_err(|_| "Nie można utworzyć katalogu modelu".to_string())?;
    let pending: u64 = PACK_FILES.iter().filter(|f| dm_id(root, f).is_none()).map(|f| f.size - on_disk(root, f)).sum();
    if free_bytes()? < pending + FREE_RESERVE_BYTES {
        return Err(format!("Za mało miejsca: potrzeba ok. {:.1} GB wolnego", (pending + FREE_RESERVE_BYTES) as f64 / 1e9));
    }
    let mut failures = vec![0u32; PACK_FILES.len()];
    set_operation("pobieranie i sprawdzanie SHA-256 plików modelu");
    loop {
        if CANCEL.load(Ordering::Acquire) { cancel_system(root, dm); return Err("Przerwano (pobrane pliki zostają)".into()); }
        // SHA-256 of a multi-GB file takes minutes: let the runtime move other tasks off this thread.
        if tokio::task::block_in_place(|| dm_step(root, dm, &mut failures))? { return Ok(()); }
        tokio::time::sleep(std::time::Duration::from_secs(2)).await;
    }
}

/// Stop unfinished system downloads (DownloadManager deletes their partial files).
pub(crate) fn cancel_system(root: &Path, dm: &impl SystemDownloads) {
    for f in PACK_FILES {
        if let Some(id) = dm_id(root, f) {
            if !matches!(dm.query(id), Ok(Some((DM_SUCCESSFUL, _)))) {
                let _ = dm.remove(id);
                let _ = fs::remove_file(dm_id_path(root, f));
            }
        }
    }
}

/// Remove the whole experimental pack (files, partials, markers).
pub(crate) fn remove_all(root: &Path) -> Result<(), String> {
    if busy() { return Err("Najpierw przerwij pobieranie lub test".into()); }
    match fs::remove_dir_all(root) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(_) => Err("Nie można usunąć plików modelu".into()),
    }
}

/// Five fixed positions with Arena-style legal move lists (python-chess).
pub(crate) const TEST_POSITIONS: &[(&str, &str)] = &[
    ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "a2a3 a2a4 b1a3 b1c3 b2b3 b2b4 c2c3 c2c4 d2d3 d2d4 e2e3 e2e4 f2f3 f2f4 g1f3 g1h3 g2g3 g2g4 h2h3 h2h4"),
    ("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "a2a3 a2a4 b1a3 b1c3 b2b3 b2b4 c2c3 c2c4 d1e2 d1f3 d1g4 d1h5 d2d3 d2d4 e1e2 f1a6 f1b5 f1c4 f1d3 f1e2 f2f3 f2f4 g1e2 g1f3 g1h3 g2g3 g2g4 h2h3 h2h4"),
    ("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3", "a2a3 a2a4 b1a3 b1c3 b2b3 b2b4 c2c3 c2c4 d1e2 d2d3 d2d4 e1e2 f1a6 f1b5 f1c4 f1d3 f1e2 f3d4 f3e5 f3g1 f3g5 f3h4 g2g3 g2g4 h1g1 h2h3 h2h4"),
    ("r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4", "a2a3 a2a4 b1a3 b1c3 b2b3 b2b4 c2c3 c4a6 c4b3 c4b5 c4d3 c4d5 c4e2 c4e6 c4f1 c4f7 d1e2 d2d3 d2d4 e1e2 e1f1 e1g1 f3d4 f3e5 f3g1 f3g5 f3h4 g2g3 g2g4 h1f1 h1g1 h2h3 h2h4"),
    ("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", "a1a2 a1a3 a1a4 a1a5 a1a6 a1a7 a1a8 a1b1 a1c1 a1d1 a1e1 a1f1 f2f3 f2f4 g1f1 g1h1 g2g3 g2g4 h2h3 h2h4"),
];

/// Blocking: start nord from `engine`, play the five positions, stop it.
pub(crate) fn run_local_test(engine: &Path, root: &Path) -> Result<serde_json::Value, String> {
    use crate::android_nord_engine::{EngineSettings, NordEngine, Tokenizer};
    use std::time::{Duration, Instant};
    if !is_complete(root) { return Err("Model nie jest jeszcze pobrany i sprawdzony".into()); }
    let tok = Tokenizer::from_gguf(&root.join("vocab-qwen4.gguf"))?;
    let t0 = Instant::now();
    set_operation("Test 5 ruchów: uruchamiam silnik nord i ładuję model (zwykle 20–60 s)");
    let mut eng = NordEngine::start(engine, root, &EngineSettings::default(), Duration::from_secs(900))?;
    let load_s = t0.elapsed().as_secs_f64();
    let mut moves = Vec::new();
    let mut last = format!("model załadowany w {load_s:.0} s");
    for (i, (fen, legal)) in TEST_POSITIONS.iter().enumerate() {
        if CANCEL.load(Ordering::Acquire) { break; }
        set_operation(&format!("Test 5 ruchów: ruch {}/{} ({last})", i + 1, TEST_POSITIONS.len()));
        let legal: Vec<String> = legal.split(' ').map(String::from).collect();
        let t = Instant::now();
        let r = eng.propose_uci(&tok, fen, &legal, Duration::from_secs(600));
        last = match &r {
            Ok((mv, _)) => format!("poprzedni: {mv} w {:.0} s", t.elapsed().as_secs_f64()),
            Err(_) => format!("poprzedni: błąd po {:.0} s", t.elapsed().as_secs_f64()),
        };
        moves.push(match r {
            Ok((mv, st)) => serde_json::json!({"ok": true, "move": mv, "seconds": t.elapsed().as_secs_f64(),
                "prompt_tokens": st.prompt_tokens, "prefill_s": st.prefill_s, "decode_s": st.decode_s}),
            Err(e) => serde_json::json!({"ok": false, "error": e, "seconds": t.elapsed().as_secs_f64()}),
        });
    }
    let t1 = Instant::now();
    set_operation("Test 5 ruchów: zamykam silnik");
    eng.shutdown()?;
    Ok(serde_json::json!({"load_s": load_s, "moves": moves, "shutdown_s": t1.elapsed().as_secs_f64(),
        "cancelled": CANCEL.load(Ordering::Acquire)}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("nord-pack-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn optional_engine_is_off_until_turned_on() {
        let d = tmp("toggle");
        if test_build() {
            assert!(enabled_in(&d));
            assert!(set_enabled_in(&d, false).is_err());
            return;
        }
        assert!(!enabled_in(&d));
        assert!(require_enabled_in(&d).is_err());
        set_enabled_in(&d, true).unwrap();
        assert!(enabled_in(&d) && require_enabled_in(&d).is_ok());
        set_enabled_in(&d, false).unwrap();
        assert!(!enabled_in(&d));
        set_enabled_in(&d, false).unwrap();
        // A directory with the marker's name does not count as "on".
        fs::create_dir_all(d.join(ENABLED_MARKER)).unwrap();
        assert!(!enabled_in(&d));
    }

    #[test]
    fn urls_are_pinned_to_the_revision() {
        for f in PACK_FILES {
            let u = file_url(f);
            assert!(u.starts_with("https://huggingface.co/off-grid-ai/qwen4-35b-a3b-phone/resolve/6bf182da8b0b9516ac30a249721630d3e9245f40/"));
            assert!(u.ends_with(f.name));
        }
        assert_eq!(total_bytes(), 23_889_439_544);
    }

    #[test]
    fn status_counts_partials_and_requires_marker() {
        let d = tmp("status");
        let small = PACK_FILES.iter().find(|f| f.name == "nvq-rank-chat.bin").unwrap();
        fs::write(partial(&d, small), vec![0u8; 100]).unwrap();
        let s = status(&d);
        assert_eq!((s.verified_files, s.downloaded), (0, 100));
        assert_eq!(space_needed(&d), total_bytes() - 100 + FREE_RESERVE_BYTES);
        // Correct size without a marker is not "verified".
        fs::write(d.join(small.name), vec![0u8; small.size as usize]).unwrap();
        assert!(!is_verified(&d, small));
        fs::remove_dir_all(d).unwrap();
    }

    #[test]
    fn finalize_rejects_wrong_hash_and_removes_partial() {
        let d = tmp("final");
        let small = PACK_FILES.iter().find(|f| f.name == "nvq-rank-chat.bin").unwrap();
        fs::write(partial(&d, small), vec![7u8; small.size as usize]).unwrap();
        let err = finalize(&d, small).unwrap_err();
        assert!(err.contains("SHA-256"));
        assert!(!partial(&d, small).exists());
        assert!(!is_verified(&d, small));
        fs::remove_dir_all(d).unwrap();
    }

    #[test]
    fn test_positions_are_valid_prompts() {
        for (fen, legal) in TEST_POSITIONS {
            let legal: Vec<String> = legal.split(' ').map(String::from).collect();
            crate::android_nord_engine::chess_prompt(fen, &legal).unwrap();
        }
    }

    #[test]
    fn busy_lock_is_exclusive_and_remove_refuses_while_busy() {
        let d = tmp("busy");
        let g = acquire().unwrap();
        assert!(acquire().is_err());
        assert!(remove_all(&d).is_err());
        drop(g);
        remove_all(&d).unwrap();
        assert!(!d.exists());
    }

    #[test]
    fn only_network_errors_are_retried() {
        assert!(is_transient("Przerwane pobieranie trunk-slim.gguf (wznów): reset"));
        assert!(is_transient("Nie udało się pobrać a: dns"));
        assert!(is_transient("Serwer zwrócił 503 dla a"));
        assert!(!is_transient("Serwer zwrócił 404 dla a"));
        assert!(!is_transient("Za mało miejsca: potrzeba ok. 26.0 GB wolnego"));
        assert!(!is_transient("Przerwano (można wznowić)"));
    }

    struct FakeDm { next: std::cell::Cell<i64>, states: std::cell::RefCell<std::collections::HashMap<i64, (i32, u64)>>, removed: std::cell::RefCell<Vec<i64>> }
    impl FakeDm { fn new() -> Self { Self { next: std::cell::Cell::new(1), states: Default::default(), removed: Default::default() } } }
    impl SystemDownloads for FakeDm {
        fn enqueue(&self, url: &str, name: &str, _t: &str) -> Result<i64, String> {
            assert!(url.starts_with("https://huggingface.co/") && name.ends_with(".partial"));
            let id = self.next.get(); self.next.set(id + 1);
            self.states.borrow_mut().insert(id, (2, 0)); Ok(id)
        }
        fn query(&self, id: i64) -> Result<Option<(i32, u64)>, String> { Ok(self.states.borrow().get(&id).copied()) }
        fn remove(&self, id: i64) -> Result<(), String> { self.removed.borrow_mut().push(id); self.states.borrow_mut().remove(&id); Ok(()) }
    }

    #[test]
    fn system_downloads_enqueue_once_restart_failures_and_report_progress() {
        let d = tmp("dm"); let root = d.as_path();
        let dm = FakeDm::new();
        let mut fails = vec![0u32; PACK_FILES.len()];
        assert!(!dm_step(root, &dm, &mut fails).unwrap());
        assert_eq!(dm.states.borrow().len(), PACK_FILES.len());
        // Running downloads are left alone.
        assert!(!dm_step(root, &dm, &mut fails).unwrap());
        assert_eq!(dm.next.get() as usize, PACK_FILES.len() + 1);
        // Progress comes from the system while running.
        dm.states.borrow_mut().insert(1, (2, 1000));
        assert_eq!(status_with(root, &dm).downloaded, 1000);
        // A failed one is removed and enqueued again.
        dm.states.borrow_mut().insert(1, (DM_FAILED, 0));
        assert!(!dm_step(root, &dm, &mut fails).unwrap());
        assert_eq!(*dm.removed.borrow(), vec![1]);
        assert_eq!(fails[0], 1);
        assert_eq!(dm_id(root, &PACK_FILES[0]), Some(PACK_FILES.len() as i64 + 1));
        let d = file_details(root, &dm);
        assert_eq!(d.len(), PACK_FILES.len());
        assert_eq!(d[0].state, "downloading");
        // Cancel stops unfinished downloads and forgets them.
        cancel_system(root, &dm);
        assert!(PACK_FILES.iter().all(|f| dm_id(root, f).is_none()));
    }
}

