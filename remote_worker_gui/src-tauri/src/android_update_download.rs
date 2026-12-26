//! Android Worker: private, bounded APK staging only.
//! This module NEVER invokes an installer or claims APK authenticity.
//! Before installation, compare APK signing certificate, package ID,
//! versionCode and coordinator-confirmed idle in a separate native gate.

use crate::android_update_asset::{verify_apk_stream, ApkCandidate};
use reqwest::{redirect, Client, Url};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

static DOWNLOAD_IN_PROGRESS: AtomicBool = AtomicBool::new(false);

struct DownloadSlot;
impl DownloadSlot {
    fn acquire() -> Result<Self, String> {
        DOWNLOAD_IN_PROGRESS.compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .map_err(|_| "Inne pobieranie aktualizacji już trwa".to_owned())?;
        Ok(Self)
    }
}
impl Drop for DownloadSlot {
    fn drop(&mut self) {
        DOWNLOAD_IN_PROGRESS.store(false, Ordering::Release);
    }
}
use tauri::{Emitter, Manager};

fn official_asset_redirect(url: &Url) -> bool {
    url.scheme() == "https"
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(url.host_str(),
            Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com"))
}

fn official_asset_api_url(url: &Url) -> bool {
    url.scheme() == "https"
        && url.host_str() == Some("api.github.com")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && url.query().is_none()
        && url.fragment().is_none()
        && url.path().strip_prefix("/repos/MarVinPL/ai-chess-arena/releases/assets/")
            .is_some_and(|id| id.bytes().all(|byte| byte.is_ascii_digit())
                && id.parse::<u64>().is_ok_and(|value| value > 0))
}

pub(crate) const MIRROR_PREFIX: &str = "https://apk.148-113-182-137.sslip.io/releases/";

/// `MIRROR_PREFIX/<release tag>/<this APK>`, nothing else.
fn official_mirror_url(url: &Url, name: &str) -> bool {
    let Some(path) = url.as_str().strip_prefix(MIRROR_PREFIX) else { return false };
    path.split_once('/').is_some_and(|(tag, file)| {
        file == name && crate::android_update_asset::split_android_tag(tag).is_some()
            && tag.bytes().all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b))
    })
}

fn download_client() -> Result<Client, String> {
    crate::tls::client_builder()
        .redirect(redirect::Policy::custom(|attempt| {
            if attempt.previous().len() > 3 || !official_asset_redirect(attempt.url()) {
                attempt.stop()
            } else {
                attempt.follow()
            }
        }))
        .connect_timeout(Duration::from_secs(12))
        .timeout(Duration::from_secs(180))
        .build()
        .map_err(|_| "Nie udało się utworzyć klienta pobierania".to_owned())
}

/// Only the official GitHub asset and its exact copy on the Arena server (#917).
fn checked_sources(candidate: &ApkCandidate, mirror: &str) -> Result<(Url, Url), String> {
    let url = Url::parse(&candidate.download_url)
        .map_err(|_| "Nieprawidłowy adres APK")?;
    let mirror = Url::parse(mirror).map_err(|_| "Nieprawidłowy adres APK")?;
    if !official_asset_api_url(&url) || !official_mirror_url(&mirror, &candidate.name) {
        return Err("Nieoficjalny adres APK".into());
    }
    Ok((url, mirror))
}

/// GitHub first, then the mirror.
/// A plain callback keeps the transfer testable without an Android context.
async fn receive_with_fallback<F: FnMut(u64, u64)>(
    client: &Client, url: Url, mirror: Url, candidate: &ApkCandidate, target: &Path, mut progress: F,
) -> Result<(), String> {
    let Err(primary) = receive_apk(client, url, official_asset_redirect, candidate, target, &mut progress).await
        else { return Ok(()) };
    receive_apk(client, mirror, |_| false, candidate, target, &mut progress).await
        .map_err(|fallback| format!("{primary} (GitHub). Serwer zapasowy: {fallback}"))
}

/// The caller has already checked `url` against its own allowed source.
pub(crate) async fn receive_apk<F: FnMut(u64, u64)>(
    client: &Client,
    url: Url,
    allowed_redirect: fn(&Url) -> bool,
    candidate: &ApkCandidate,
    target: &Path,
    mut progress: F,
) -> Result<(), String> {
    if candidate.size < 1024 || candidate.size > 200 * 1024 * 1024 {
        return Err("Nieprawidłowy rozmiar APK".into());
    }

    let mut response = client.get(url.clone())
        .header(reqwest::header::USER_AGENT, "ai-chess-arena-worker-apk-staging")
        .header(reqwest::header::ACCEPT, "application/octet-stream")
        .send().await.map_err(|_| "Nie udało się pobrać APK")?;
    if response.status() != reqwest::StatusCode::OK
        || !(response.url() == &url || allowed_redirect(response.url())) {
        return Err("Nieprawidłowa odpowiedź serwera APK".into());
    }
    if response.content_length().map(|n| n != candidate.size).unwrap_or(false) {
        return Err("Rozmiar pobranego APK nie zgadza się z wydaniem".into());
    }

    // create_new prevents overwriting cached files or following a file symlink.
    let temporary = target.with_extension("apk.partial");
    let mut file = OpenOptions::new().write(true).create_new(true)
        .open(&temporary).map_err(|_| "Nie można utworzyć prywatnego pliku APK")?;
    let result = async {
        let mut received = 0u64;
        while let Some(chunk) = response.chunk().await
            .map_err(|_| "Przerwano pobieranie APK")? {
            received = received.checked_add(chunk.len() as u64)
                .ok_or("Przekroczono limit APK")?;
            if received > candidate.size { return Err("APK przekracza dozwolony rozmiar".into()); }
            file.write_all(&chunk).map_err(|_| "Błąd zapisu APK")?;
            progress(received, candidate.size);
        }
        if received != candidate.size {
            return Err("Pobrany APK jest niekompletny".into());
        }
        publish_verified(file, &temporary, candidate, target)
    }.await;
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

/// Re-reads the written file and gives it its final name only when it matches.
fn publish_verified(mut file: fs::File, temporary: &Path, candidate: &ApkCandidate, target: &Path) -> Result<(), String> {
    file.flush().map_err(|_| "Błąd zapisu APK")?;
    file.sync_all().map_err(|_| "Błąd zapisu APK")?;
    drop(file);
    let mut staged = fs::File::open(temporary)
        .map_err(|_| "Nie można ponownie odczytać APK")?;
    if !verify_apk_stream(&mut staged, candidate)
        .map_err(|_| "Błąd weryfikacji SHA-256")? {
        return Err("Nieprawidłowa suma SHA-256 APK".into());
    }
    drop(staged);
    if target.exists() {
        return Err("W prywatnym katalogu jest już ten plik aktualizacji".into());
    }
    fs::rename(temporary, target).map_err(|_| "Nie można zachować APK")?;
    Ok(())
}

/// Private verified copy of an APK that Android downloaded to external storage (#855).
/// The copy is what gets verified: the external file could still change.
pub(crate) fn stage_local_apk(source: &Path, candidate: &ApkCandidate, target: &Path) -> Result<(), String> {
    use std::io::Read;
    let input = fs::File::open(source).map_err(|_| "Nie można odczytać pobranego APK")?;
    let temporary = target.with_extension("apk.partial");
    let mut file = OpenOptions::new().write(true).create_new(true)
        .open(&temporary).map_err(|_| "Nie można utworzyć prywatnego pliku APK")?;
    let result = match std::io::copy(&mut input.take(candidate.size + 1), &mut file) {
        Ok(copied) if copied == candidate.size => publish_verified(file, &temporary, candidate, target),
        Ok(_) => Err("Rozmiar pobranego APK nie zgadza się z wydaniem".into()),
        Err(_) => Err("Błąd zapisu APK".into()),
    };
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

pub(crate) fn staged_apk_path(
    app: &tauri::AppHandle, operation_id: &str,
) -> Result<std::path::PathBuf, String> {
    if operation_id.len() != 64 || !operation_id.bytes().all(|b| {
        b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
    }) {
        return Err("Nieprawidłowy identyfikator aktualizacji APK".into());
    }
    Ok(app.path().app_cache_dir()
        .map_err(|_| "Brak prywatnego katalogu aktualizacji")?
        .join("worker-apk-updates").join(format!("{operation_id}.apk")))
}

pub(crate) async fn stage_candidate(
    app: &tauri::AppHandle,
    candidate: ApkCandidate,
    mirror: &str,
    operation_id: &str,
) -> Result<(), String> {
    let _download_slot = DownloadSlot::acquire()?;
    let target = staged_apk_path(app, operation_id)?;
    let root = target.parent().ok_or("Brak katalogu APK")?;
    fs::create_dir_all(root).map_err(|_| "Nie można przygotować katalogu APK")?;
    // A previously verified download is reusable; corrupted or stale cache
    // is removed before retry. A symlink is never accepted as a staged APK.
    if let Ok(metadata) = fs::symlink_metadata(&target) {
        let existing_valid = metadata.file_type().is_file()
            && fs::File::open(&target)
                .ok().and_then(|mut f| verify_apk_stream(&mut f, &candidate).ok())
                == Some(true);
        if existing_valid { return Ok(()); }
        if !metadata.file_type().is_file() {
            return Err("Nieprawidłowy typ pliku APK w pamięci podręcznej".into());
        }
        fs::remove_file(&target).map_err(|_| "Nie można usunąć uszkodzonego APK")?;
    }
    // Only one transfer can run within this process; a leftover .partial
    // after a previous process crash can be safely removed before retry.
    let partial = target.with_extension("apk.partial");
    if partial.exists() {
        fs::remove_file(&partial).map_err(|_| "Nie można wyczyścić przerwanego pobierania")?;
    }
    let (url, mirror_url) = checked_sources(&candidate, mirror)?;
    #[cfg(target_os = "android")]
    let system = {
        use crate::android_apk_system_download::{fetch, AndroidApkDownloads, Halt, LIMITS};
        match fetch(&AndroidApkDownloads, &[url.as_str(), mirror_url.as_str()], operation_id, &candidate, &target, &LIMITS,
            |received, waiting| {
                let _ = app.emit("worker-apk-download-progress",
                    serde_json::json!({"received":received, "total":candidate.size, "waiting":waiting}));
            }).await {
            Ok(()) => None,
            Err(Halt::Stop(reason)) => return Err(reason),
            Err(Halt::Source(reason)) => Some(reason),
        }
    };
    #[cfg(not(target_os = "android"))]
    let system = Some("Pobieranie systemowe działa tylko na Androidzie".to_owned());
    // Updating must not depend on DownloadManager: the app's own transfer stays as the last resort.
    if let Some(system) = system {
        let client = download_client()?;
        receive_with_fallback(&client, url, mirror_url, &candidate, &target, |received, total| {
            let _ = app.emit("worker-apk-download-progress",
                serde_json::json!({"received":received, "total":total}));
        }).await.map_err(|own| format!("{system}. Pobieranie w aplikacji: {own}"))?;
    }
    let _ = app.emit("worker-apk-download-progress",
        serde_json::json!({"received":candidate.size,"total":candidate.size,"verified":true}));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_official_numeric_asset_urls_are_accepted() {
        let prefix = "https://api.github.com/repos/MarVinPL/ai-chess-arena/releases/assets/";
        assert!(official_asset_api_url(&Url::parse(&format!("{prefix}815635420")).unwrap()));
        for tail in ["0", "", "1?asset=2", "1#", "1/2", "18446744073709551616"] {
            assert!(!official_asset_api_url(&Url::parse(&format!("{prefix}{tail}")).unwrap()));
        }
        let other_repo = "https://api.github.com/repos/other/ai-chess-arena/releases/assets/815635420";
        assert!(!official_asset_api_url(&Url::parse(other_repo).unwrap()));
    }

    #[test]
    fn only_the_exact_apk_on_the_arena_mirror_is_accepted() {
        let name = "ai-chess-arena-worker-v0.1.13-arm64.apk";
        let ok = |raw: String| official_mirror_url(&Url::parse(&raw).unwrap(), name);
        assert!(ok(format!("{MIRROR_PREFIX}worker-v0.1.13/{name}")));
        assert!(ok(format!("{MIRROR_PREFIX}worker-v0.1.13-test.2/{name}")));
        assert!(ok(format!("{MIRROR_PREFIX}worker-android-v0.1.13/{name}")));
        for raw in [
            format!("{MIRROR_PREFIX}worker-windows-v0.1.13/{name}"),
            format!("{MIRROR_PREFIX}worker-v0.1.13/other.apk"),
            format!("{MIRROR_PREFIX}worker-v0.1.13/x/{name}"),
            format!("{MIRROR_PREFIX}worker-v0.1.13/{name}?a=1"),
            format!("{MIRROR_PREFIX}worker-windows-v0.1.8/{name}").replace("worker-windows", "other"),
            format!("{MIRROR_PREFIX}{name}"),
            format!("http://apk.148-113-182-137.sslip.io/releases/worker-v0.1.13/{name}"),
            format!("https://evil.test/releases/worker-v0.1.13/{name}"),
        ] {
            assert!(!ok(raw.clone()), "{raw}");
        }
    }

    /// Answers one request on localhost with the given status and body.
    fn serve_once(status: &'static str, body: Vec<u8>) -> Url {
        use std::io::Read;
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = Url::parse(&format!("http://{}/a.apk", listener.local_addr().unwrap())).unwrap();
        std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let _ = stream.read(&mut [0u8; 4096]);
            let head = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
            let _ = stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(&body));
        });
        url
    }

    #[test]
    fn mirror_is_used_after_a_github_failure_and_checked_the_same_way() {
        use sha2::{Digest, Sha256};
        let apk = vec![7u8; 2048];
        let candidate = ApkCandidate {
            name: "a.apk".into(), download_url: String::new(), size: 2048,
            expected_sha256: crate::hexfmt::hex(Sha256::digest(&apk)),
        };
        let client = crate::tls::client_builder().no_proxy().build().unwrap();
        let root = std::env::temp_dir().join(format!("arena-mirror-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        let run = |primary: Url, mirror: Url, file: &str| {
            let target = root.join(file);
            let result = tauri::async_runtime::block_on(
                receive_with_fallback(&client, primary, mirror, &candidate, &target, |_, _| {}));
            assert!(!target.with_extension("apk.partial").exists());
            assert_eq!(result.is_ok(), target.exists());
            result
        };
        assert!(run(serve_once("403 Forbidden", vec![]), serve_once("200 OK", apk.clone()), "limit.apk").is_ok());
        // A damaged GitHub transfer does not leave a file that blocks the mirror.
        assert!(run(serve_once("200 OK", vec![8u8; 2048]), serve_once("200 OK", apk.clone()), "damaged.apk").is_ok());
        let error = run(serve_once("500 Error", vec![]), serve_once("200 OK", vec![8u8; 2048]), "bad.apk").unwrap_err();
        assert!(error.contains("GitHub") && error.contains("SHA-256"), "{error}");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_one_staging_transfer_can_hold_the_lock() {
        let first = DownloadSlot::acquire().unwrap();
        assert!(DownloadSlot::acquire().is_err());
        drop(first);
        assert!(DownloadSlot::acquire().is_ok());
    }

    #[test]
    fn redirect_restrictions_reject_insecure_or_non_github_destinations() {
        for raw in [
            "http://release-assets.githubusercontent.com/a",
            "https://evil.test/a",
            "https://github.com/MarVinPL/ai-chess-arena/a",
            "https://release-assets.githubusercontent.com.evil.test/a",
            "https://user@objects.githubusercontent.com/a",
            "https://objects.githubusercontent.com:8443/a",
        ] {
            assert!(!official_asset_redirect(&Url::parse(raw).unwrap()), "{raw}");
        }
        assert!(official_asset_redirect(&Url::parse(
            "https://release-assets.githubusercontent.com/a?token=x").unwrap()));
    }
}
