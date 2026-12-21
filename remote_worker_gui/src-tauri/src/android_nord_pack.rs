//! Issue #841, local in-app experiment: download the pinned Qwen4-35B-A3B r13
//! text pack straight from Hugging Face into app-private storage and run the
//! nord adapter locally on five fixed chess positions.
//!
//! Compiled in only when the APK is built with `ARENA_EXPERIMENTAL_NORD=1`
//! (`experimental_enabled`). Release builds never set it, so every command
//! here answers "wyłączone". Nothing talks to the Arena: no token, no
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

pub(crate) fn experimental_enabled() -> bool {
    option_env!("ARENA_EXPERIMENTAL_NORD") == Some("1")
}

pub(crate) fn require_enabled() -> Result<(), String> {
    if experimental_enabled() { Ok(()) } else { Err("Eksperyment Qwen4/nord jest wyłączony w tej wersji".into()) }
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

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut f = File::open(path).map_err(|_| "Nie można odczytać pliku do weryfikacji".to_string())?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        if CANCEL.load(Ordering::Acquire) { return Err("Przerwano".into()); }
        let n = f.read(&mut buf).map_err(|_| "Błąd odczytu przy weryfikacji".to_string())?;
        if n == 0 { break; }
        h.update(&buf[..n]);
    }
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
impl Drop for Busy { fn drop(&mut self) { BUSY.store(false, Ordering::Release); } }
pub(crate) fn acquire() -> Result<Busy, String> {
    BUSY.compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .map(|_| { CANCEL.store(false, Ordering::Release); Busy })
        .map_err(|_| "Inna operacja Qwen4 już trwa".into())
}
pub(crate) fn cancel() { CANCEL.store(true, Ordering::Release); }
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
    let mut eng = NordEngine::start(engine, root, &EngineSettings::default(), Duration::from_secs(900))?;
    let load_s = t0.elapsed().as_secs_f64();
    let mut moves = Vec::new();
    for (fen, legal) in TEST_POSITIONS {
        if CANCEL.load(Ordering::Acquire) { break; }
        let legal: Vec<String> = legal.split(' ').map(String::from).collect();
        let t = Instant::now();
        let r = eng.propose_uci(&tok, fen, &legal, Duration::from_secs(600));
        moves.push(match r {
            Ok((mv, st)) => serde_json::json!({"ok": true, "move": mv, "seconds": t.elapsed().as_secs_f64(),
                "prompt_tokens": st.prompt_tokens, "prefill_s": st.prefill_s, "decode_s": st.decode_s}),
            Err(e) => serde_json::json!({"ok": false, "error": e, "seconds": t.elapsed().as_secs_f64()}),
        });
    }
    let t1 = Instant::now();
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
    fn disabled_unless_built_with_flag() {
        assert_eq!(experimental_enabled(), option_env!("ARENA_EXPERIMENTAL_NORD") == Some("1"));
        if !experimental_enabled() { assert!(require_enabled().is_err()); }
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
}
