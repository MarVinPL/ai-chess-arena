//! Issue #887: the separate Qwen4 test app (`ARENA_TEST_APP_UPDATES=1`) checks
//! its own private index and installs a newer build after Android's consent.
//!
//! The index address is not in this public source. The signing job writes it to
//! an APK asset, so only a test APK signed with the pinned key knows it. The
//! index is still only a hint: file address, size, SHA-256, package, signer and
//! a higher versionCode are all checked here before Android gets the file.
//! Nothing here touches the official Worker's updater, journals or the Arena.
use crate::android_update_asset::ApkCandidate;
use reqwest::Url;
use serde_json::Value;

const APP: &str = "worker-android-qwen4-test";
const PACKAGE: &str = "pl.marvin.aichessarena.worker.nord";
const CERTIFICATE_SHA256: &str = "2bb4991bf7a7ed699c849224c52ec84fad39baa61b0e69157e3e44adfa658e37";
const MAX_INDEX_BYTES: usize = 256 * 1024;
const MAX_NOTES_CHARS: usize = 4096;

/// Only worker-qwen4-test-apk.yml builds with this flag; the official Worker has its own updater.
pub(crate) fn enabled() -> bool { option_env!("ARENA_TEST_APP_UPDATES") == Some("1") }

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct TestRelease {
    pub(crate) version: String,
    pub(crate) version_code: u64,
    pub(crate) notes: String,
    pub(crate) apk: ApkCandidate,
}

/// `https://host/<dir>/index.json`, nothing else in the address.
fn index_url(asset: &str) -> Result<Url, String> {
    let invalid = "Nieprawidłowy adres indeksu testowego";
    let data: Value = serde_json::from_str(asset).map_err(|_| invalid)?;
    let url = Url::parse(data.get("index_url").and_then(Value::as_str).ok_or(invalid)?).map_err(|_| invalid)?;
    let plain = url.scheme() == "https" && url.port().is_none() && url.username().is_empty()
        && url.password().is_none() && url.query().is_none() && url.fragment().is_none();
    if !plain || !url.path().ends_with("/index.json") { return Err(invalid.into()); }
    Ok(url)
}

/// The newest test build, or `None` when the index has none.
fn parse_index(data: &Value, index: &Url) -> Result<Option<TestRelease>, String> {
    let invalid = "Nieprawidłowy indeks testowy";
    if data.get("schema").and_then(Value::as_u64) != Some(1) { return Err(invalid.into()); }
    let release = data.pointer(&format!("/apps/{APP}/prerelease")).ok_or(invalid)?;
    if release.is_null() { return Ok(None); }
    let text = |value: &Value, key: &str| value.get(key).and_then(Value::as_str).map(str::to_owned).ok_or(invalid);
    let version = text(release, "version")?;
    let version_code = release.get("version_code").and_then(Value::as_u64)
        .filter(|code| (1..=i32::MAX as u64).contains(code)).ok_or(invalid)?;
    let version_ok = !version.is_empty() && version.len() <= 40
        && version.bytes().all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b));
    let signing = release.get("signing").ok_or(invalid)?;
    if !version_ok || text(release, "package")? != PACKAGE
        || text(signing, "type")? != "android-cert-sha256" || text(signing, "value")? != CERTIFICATE_SHA256 {
        return Err(invalid.into());
    }
    let [file] = release.get("files").and_then(Value::as_array).ok_or(invalid)?.as_slice() else {
        return Err(invalid.into());
    };
    let name = format!("worker-qwen4-test-{version_code}.apk");
    // Only a file next to the index: same host and directory, exact name.
    let expected = index.join(&name).map_err(|_| invalid)?;
    let expected_sha256 = text(file, "sha256")?;
    let size = file.get("size").and_then(Value::as_u64).ok_or(invalid)?;
    if text(file, "abi")? != "arm64-v8a" || text(file, "url")? != expected.as_str()
        || !(1024..=200 * 1024 * 1024).contains(&size)
        || expected_sha256.len() != 64
        || !expected_sha256.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err(invalid.into());
    }
    let notes = release.get("notes").and_then(Value::as_str).unwrap_or("").trim()
        .chars().take(MAX_NOTES_CHARS).collect();
    Ok(Some(TestRelease { version, version_code, notes,
        apk: ApkCandidate { name, download_url: expected.into(), size, expected_sha256 } }))
}

/// `package,versionCode,certificateSha256` as read by Android's PackageManager.
fn own_version_code(identity: &str) -> Result<u64, String> {
    let mut parts = identity.split(',');
    match (parts.next(), parts.next().and_then(|v| v.parse::<u64>().ok()), parts.next(), parts.next()) {
        (Some(PACKAGE), Some(code), Some(CERTIFICATE_SHA256), None) if code > 0 => Ok(code),
        _ => Err("Pakiet lub podpis nie należy do aplikacji testowej Qwen4".into()),
    }
}

/// Message for a final PackageInstaller status; `None` while Android still waits.
fn install_outcome(status: i32) -> Option<Result<(), String>> {
    Some(match status {
        0 => Ok(()),
        3 => Err("Instalacja anulowana".into()),
        4 => Err("Android zablokował instalację".into()),
        5 => Err("Android odrzucił APK: niezgodny z zainstalowaną aplikacją. Nie odinstalowuj jej, bo usuniesz model".into()),
        6 => Err("Za mało miejsca na instalację".into()),
        7 => Err("APK nie pasuje do tego telefonu".into()),
        status if status > 0 => Err("Instalacja nie powiodła się".into()),
        _ => return None,
    })
}

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use crate::android_nord_dm::with_app_class;
    use crate::jni_bridge::{object_to_string, JniFail};
    use jni::objects::{JClass, JObject, JValue};
    use jni::Env;
    use std::path::{Path, PathBuf};
    use std::time::Duration;
    use tauri::{Emitter, Manager};

    fn with_class<T>(failed: &'static str,
        action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JClass<'_>) -> Result<T, JniFail>) -> Result<T, String> {
        with_app_class("pl.marvin.aichessarena.worker.WorkerTestUpdate",
            "Ta wersja nie ma aktualizacji z indeksu testowego", failed, action)
    }

    fn index_asset() -> Result<String, String> {
        let missing = "Ten APK nie ma adresu indeksu testowego";
        with_class(missing, |env, context, class| {
            let text = env.call_static_method(class, jni::jni_str!("indexAsset"),
                jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])
                .map_err(|_| missing)?.l()?;
            Ok(object_to_string(env, text)?)
        })
    }

    /// Version code of this app (`None`) or of an APK file; wrong package or signer is an error.
    fn version_code(apk: Option<&Path>) -> Result<u64, String> {
        let failed = "Android nie odczytał podpisu APK";
        let path = apk.map(|p| p.to_str().ok_or("Nieprawidłowa ścieżka APK")).transpose()?.unwrap_or("");
        own_version_code(&with_class(failed, |env, context, class| {
            let path = env.new_string(path)?;
            let text = env.call_static_method(class, jni::jni_str!("identity"),
                jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)Ljava/lang/String;"),
                &[JValue::Object(context), JValue::Object(path.as_ref())]).map_err(|_| failed)?.l()?;
            Ok(object_to_string(env, text)?)
        })?)
    }

    fn client(timeout: Duration) -> Result<reqwest::Client, String> {
        crate::tls::client_builder().https_only(true).redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(12)).timeout(timeout)
            .build().map_err(|_| "Błąd klienta HTTPS".into())
    }

    async fn newest() -> Result<Option<TestRelease>, String> {
        let index = index_url(&index_asset()?)?;
        let response = client(Duration::from_secs(15))?.get(index.clone())
            .send().await.map_err(|_| "Brak połączenia z indeksem testowym")?;
        // Also 404: this app came from that address, so a missing index is never "up to date" (#949).
        if response.status() != reqwest::StatusCode::OK { return Err("Indeks testowy jest niedostępny".into()); }
        parse_index(&crate::bounded_json_response(response, MAX_INDEX_BYTES).await?, &index)
    }

    pub(crate) async fn check() -> Result<Value, String> {
        let installed = version_code(None)?;
        let newer = newest().await?.filter(|release| release.version_code > installed);
        Ok(serde_json::json!({"supported": true, "installed": installed, "newer": newer.map(|release|
            serde_json::json!({"version": release.version, "version_code": release.version_code,
                "size": release.apk.size, "notes": release.notes}))}))
    }

    fn verified(apk: &Path, release: &TestRelease) -> bool {
        std::fs::symlink_metadata(apk).is_ok_and(|m| m.file_type().is_file())
            && std::fs::File::open(apk).ok()
                .and_then(|mut file| crate::android_update_asset::verify_apk_stream(&mut file, &release.apk).ok())
                == Some(true)
    }

    async fn stage(app: &tauri::AppHandle, release: &TestRelease) -> Result<PathBuf, String> {
        let dir = app.path().app_cache_dir().map_err(|_| "Brak prywatnego katalogu aktualizacji")?.join("test-app-updates");
        let target = dir.join(&release.apk.name);
        if verified(&target, release) {
            // The page waits for this to know the file is here, also when nothing is downloaded.
            let _ = app.emit("test-app-update-progress",
                serde_json::json!({"received": release.apk.size, "total": release.apk.size}));
            return Ok(target);
        }
        // Older or interrupted downloads; the app is the only writer here.
        if dir.exists() { std::fs::remove_dir_all(&dir).map_err(|_| "Nie można wyczyścić starych pobrań")?; }
        std::fs::create_dir_all(&dir).map_err(|_| "Nie można przygotować katalogu APK")?;
        let url = Url::parse(&release.apk.download_url).map_err(|_| "Nieprawidłowy adres APK")?;
        // #855: Android downloads in the background; the app's own transfer is the last resort.
        use crate::android_apk_system_download::{fetch, AndroidApkDownloads, Halt, LIMITS};
        let system = fetch(&AndroidApkDownloads, &[url.as_str()], &release.apk.expected_sha256, &release.apk, &target,
            &LIMITS, |received, waiting| {
                let _ = app.emit("test-app-update-progress",
                    serde_json::json!({"received": received, "total": release.apk.size, "waiting": waiting}));
            }).await;
        match system {
            Ok(()) => return Ok(target),
            Err(Halt::Stop(reason)) => return Err(reason),
            Err(Halt::Source(reason)) => crate::android_update_download::receive_apk(
                &client(Duration::from_secs(900))?, url, |_| false, &release.apk, &target, |received, total| {
                    let _ = app.emit("test-app-update-progress", serde_json::json!({"received": received, "total": total}));
                }).await.map_err(|own| format!("{reason}. Pobieranie w aplikacji: {own}"))?,
        }
        Ok(target)
    }

    pub(crate) async fn install(app: &tauri::AppHandle, chosen: u64) -> Result<String, String> {
        let installed = version_code(None)?;
        let release = newest().await?.filter(|release| release.version_code == chosen && chosen > installed)
            .ok_or("Wersja w indeksie się zmieniła. Sprawdź jeszcze raz")?;
        let allowed = with_class("Nie można sprawdzić zgody na instalację", |env, context, class| {
            let allowed = env.call_static_method(class, jni::jni_str!("canInstall"),
                jni::jni_sig!("(Landroid/content/Context;)Z"), &[JValue::Object(context)])?.z()?;
            if !allowed {
                env.call_static_method(class, jni::jni_str!("openInstallPermission"),
                    jni::jni_sig!("(Landroid/content/Context;)V"), &[JValue::Object(context)])?;
            }
            Ok(allowed)
        })?;
        if !allowed { return Err("Zezwól tej aplikacji na instalowanie, wróć tutaj i naciśnij jeszcze raz".into()); }
        let apk = stage(app, &release).await?;
        if version_code(Some(&apk))? != chosen { return Err("APK ma inną wersję niż indeks".into()); }
        // Issue #487: this app has no event history of updates; a failure changes nothing.
        let _ = crate::android_alerts::show(crate::worker_notifications::Category::Updates);
        let path = apk.to_str().ok_or("Nieprawidłowa ścieżka APK")?.to_owned();
        // Installing ends the process; leave a panel command time to report first.
        tokio::time::sleep(Duration::from_secs(5)).await;
        let session = tauri::async_runtime::spawn_blocking(move || {
            let failed = "Android nie przyjął APK do instalacji";
            with_class(failed, |env, context, class| {
                let path = env.new_string(&path)?;
                Ok(env.call_static_method(class, jni::jni_str!("install"),
                    jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)I"),
                    &[JValue::Object(context), JValue::Object(path.as_ref())]).map_err(|_| failed)?.i()?)
            })
        }).await.map_err(|_| "Przerwano instalację")??;
        // On success Android ends this process, so mostly refusals are seen here.
        for _ in 0..180 {
            tokio::time::sleep(Duration::from_secs(1)).await;
            if let Some((id, status)) = crate::android_update_package_installer::read_callback_snapshot()? {
                if id == session {
                    if let Some(result) = install_outcome(status) { return result.map(|()| "Zainstalowano".into()); }
                }
            }
        }
        Ok("Dokończ instalację w oknie Androida".into())
    }
}
#[cfg(target_os = "android")]
pub(crate) use android::{check, install};

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const INDEX: &str = "https://apk.example.test/qwen4-test/abc/index.json";

    fn index() -> Url { index_url(&json!({"index_url": INDEX}).to_string()).unwrap() }

    /// Same shape as `scripts/qwen4_test_receiver.py` writes (checked in tests/test_qwen4_test_app_update.py).
    fn sample() -> Value {
        serde_json::from_str(include_str!("../tests/qwen4_test_index.json")).unwrap()
    }

    #[test]
    fn reads_the_newest_build() {
        let release = parse_index(&sample(), &index()).unwrap().unwrap();
        assert_eq!((release.version.as_str(), release.version_code), ("0.1.10-test.2", 2_000_002));
        assert_eq!(release.notes, "Nowy przycisk");
        assert_eq!(release.apk.download_url, "https://apk.example.test/qwen4-test/abc/worker-qwen4-test-2000002.apk");
        let mut empty = sample();
        empty["apps"][APP]["prerelease"] = Value::Null;
        assert_eq!(parse_index(&empty, &index()), Ok(None));
    }

    #[test]
    fn refuses_anything_but_our_own_file() {
        for (path, value) in [
            ("/schema", json!(2)),
            ("/apps/worker-android-qwen4-test/prerelease/package", json!("pl.marvin.aichessarena.worker")),
            ("/apps/worker-android-qwen4-test/prerelease/version", json!("<b>1</b>")),
            ("/apps/worker-android-qwen4-test/prerelease/version_code", json!(2_000_003)),
            ("/apps/worker-android-qwen4-test/prerelease/signing/value", json!("0".repeat(64))),
            ("/apps/worker-android-qwen4-test/prerelease/files", json!([])),
            ("/apps/worker-android-qwen4-test/prerelease/files/0/abi", json!("x86_64")),
            ("/apps/worker-android-qwen4-test/prerelease/files/0/size", json!(201 * 1024 * 1024)),
            ("/apps/worker-android-qwen4-test/prerelease/files/0/sha256", json!("A".repeat(64))),
            ("/apps/worker-android-qwen4-test/prerelease/files/0/url", json!("https://evil.test/qwen4-test/abc/worker-qwen4-test-2000002.apk")),
            ("/apps/worker-android-qwen4-test/prerelease/files/0/url", json!("https://apk.example.test/other/worker-qwen4-test-2000002.apk")),
        ] {
            let mut data = sample();
            *data.pointer_mut(path).unwrap() = value;
            assert!(parse_index(&data, &index()).is_err(), "{path}");
        }
    }

    #[test]
    fn index_address_must_be_plain_https() {
        for raw in ["http://a.test/x/index.json", "https://u@a.test/x/index.json", "https://a.test:8443/x/index.json",
                    "https://a.test/x/index.json?a=1", "https://a.test/x/other.json", ""] {
            assert!(index_url(&json!({"index_url": raw}).to_string()).is_err(), "{raw}");
        }
        assert!(index_url("{}").is_err());
    }

    #[test]
    fn only_the_test_app_with_its_own_key_is_accepted() {
        assert_eq!(own_version_code(&format!("{PACKAGE},2000002,{CERTIFICATE_SHA256}")), Ok(2_000_002));
        for identity in [format!("pl.marvin.aichessarena.worker,1011,{CERTIFICATE_SHA256}"),
                         format!("{PACKAGE},2000002,{}", "0".repeat(64)), format!("{PACKAGE},0,{CERTIFICATE_SHA256}"),
                         format!("{PACKAGE},2000002,{CERTIFICATE_SHA256},x"), String::new()] {
            assert!(own_version_code(&identity).is_err(), "{identity}");
        }
    }

    #[test]
    fn android_status_is_final_only_after_the_person_answers() {
        assert_eq!(install_outcome(-1), None);
        assert_eq!(install_outcome(0), Some(Ok(())));
        for status in 1..=8 { assert!(matches!(install_outcome(status), Some(Err(_)))); }
    }
}
