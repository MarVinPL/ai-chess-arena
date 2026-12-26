//! Issue #855: APK updates fetched by the Android system DownloadManager, so the
//! transfer survives the app going to the background (HyperOS cuts its sockets).
//! DownloadManager follows redirects on its own, so nothing here trusts the
//! source: the file is copied to private storage and must match the size and
//! SHA-256 of the chosen release. Signer and version are checked later, as before.

use crate::android_update_asset::ApkCandidate;
use crate::android_update_download::stage_local_apk;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

// android.app.DownloadManager status and reason codes.
const PAUSED: i32 = 4;
const SUCCESSFUL: i32 = 8;
const FAILED: i32 = 16;
const WAITING_TO_RETRY: i32 = 1;

pub(crate) trait ApkDownloads {
    /// Joins the known download of this update or starts one; returns its id.
    fn start(&self, url: &str, operation_id: &str, title: &str) -> Result<i64, String>;
    /// `(status, bytes so far, reason)`, or `None` when the person cancelled it.
    fn query(&self, id: i64) -> Result<Option<(i32, u64, i32)>, String>;
    /// Also deletes the downloaded file.
    fn remove(&self, id: i64) -> Result<(), String>;
    fn file(&self, operation_id: &str) -> Result<PathBuf, String>;
}

pub(crate) struct Limits {
    pub(crate) poll: Duration,
    /// How long a failing server may be retried before the next source is used.
    pub(crate) retrying: Duration,
    /// How long the app watches; the system goes on downloading after that.
    /// Below the page's 30 minutes for resuming Arena jobs paused for an update.
    pub(crate) watching: Duration,
}
#[cfg(target_os = "android")]
pub(crate) const LIMITS: Limits = Limits {
    poll: Duration::from_secs(1), retrying: Duration::from_secs(90), watching: Duration::from_secs(20 * 60),
};

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Halt {
    /// This source did not deliver the file; another one may.
    Source(String),
    /// Do not try anything else.
    Stop(String),
}

/// `progress` gets the bytes so far and whether Android waits for a network.
async fn transfer(dm: &impl ApkDownloads, url: &str, operation_id: &str, candidate: &ApkCandidate,
    limits: &Limits, progress: &mut impl FnMut(u64, bool)) -> Result<i64, Halt> {
    let id = dm.start(url, operation_id, &candidate.name).map_err(Halt::Source)?;
    let started = Instant::now();
    let (mut best, mut moved) = (0u64, Instant::now());
    loop {
        // Status first: after a long freeze of the app the download may simply be ready.
        let Some((status, bytes, reason)) = dm.query(id).map_err(Halt::Source)? else {
            return Err(Halt::Stop("Pobieranie anulowane".into()));
        };
        let give_up = |why: String| {
            let _ = dm.remove(id);
            Err(Halt::Source(why))
        };
        if bytes > candidate.size { return give_up("APK przekracza dozwolony rozmiar".into()); }
        progress(bytes, status == PAUSED);
        match status {
            SUCCESSFUL => return Ok(id),
            FAILED => return give_up(format!("Android nie pobrał APK, kod {reason}")),
            _ => {}
        }
        if bytes > best || !(status == PAUSED && reason == WAITING_TO_RETRY) {
            (best, moved) = (best.max(bytes), Instant::now());
        } else if moved.elapsed() >= limits.retrying {
            return give_up("Serwer APK nie odpowiada".into());
        }
        if started.elapsed() >= limits.watching {
            return Err(Halt::Stop("Pobieranie trwa dalej w tle. Uruchom je ponownie, aby wrócić do postępu".into()));
        }
        tokio::time::sleep(limits.poll).await;
    }
}

/// Tries the sources in order until one gives the exact file, then keeps a
/// verified private copy at `target` and drops the system's copy.
pub(crate) async fn fetch(dm: &impl ApkDownloads, sources: &[&str], operation_id: &str, candidate: &ApkCandidate,
    target: &Path, limits: &Limits, mut progress: impl FnMut(u64, bool)) -> Result<(), Halt> {
    let mut errors = Vec::new();
    for url in sources {
        let result = match transfer(dm, url, operation_id, candidate, limits, &mut progress).await {
            Ok(id) => {
                let staged = dm.file(operation_id).and_then(|file| stage_local_apk(&file, candidate, target));
                let _ = dm.remove(id);
                staged.map_err(Halt::Source)
            }
            Err(halt) => Err(halt),
        };
        match result {
            Err(Halt::Source(error)) => errors.push(error),
            done => return done,
        }
    }
    Err(Halt::Source(errors.join("; ")))
}

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use crate::android_nord_dm::with_app_class;
    use crate::jni_bridge::{object_to_string, JniFail};
    use jni::objects::{JClass, JObject, JValue};
    use jni::Env;

    pub(crate) struct AndroidApkDownloads;

    fn with_class<T>(failed: &'static str,
        action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JClass<'_>) -> Result<T, JniFail>) -> Result<T, String> {
        with_app_class("pl.marvin.aichessarena.worker.WorkerApkDownloads",
            "Brak pobierania APK w tle w tej wersji", failed, action)
    }

    impl ApkDownloads for AndroidApkDownloads {
        fn start(&self, url: &str, operation_id: &str, title: &str) -> Result<i64, String> {
            let failed = "Android odrzucił pobieranie APK";
            with_class(failed, |env, context, class| {
                let (url, id, title) = (env.new_string(url)?, env.new_string(operation_id)?, env.new_string(title)?);
                Ok(env.call_static_method(class, jni::jni_str!("start"),
                    jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)J"),
                    &[JValue::Object(context), JValue::Object(url.as_ref()), JValue::Object(id.as_ref()),
                        JValue::Object(title.as_ref())]).map_err(|_| failed)?.j()?)
            })
        }

        fn query(&self, id: i64) -> Result<Option<(i32, u64, i32)>, String> {
            let failed = "Android nie podał stanu pobierania APK";
            let raw = with_class(failed, |env, context, class| {
                let text = env.call_static_method(class, jni::jni_str!("query"),
                    jni::jni_sig!("(Landroid/content/Context;J)Ljava/lang/String;"),
                    &[JValue::Object(context), JValue::Long(id)]).map_err(|_| failed)?.l()?;
                Ok(object_to_string(env, text)?)
            })?;
            parse_state(&raw).ok_or_else(|| failed.into())
        }

        fn remove(&self, id: i64) -> Result<(), String> {
            let failed = "Nie można usunąć pobierania APK";
            with_class(failed, |env, context, class| {
                env.call_static_method(class, jni::jni_str!("remove"), jni::jni_sig!("(Landroid/content/Context;J)I"),
                    &[JValue::Object(context), JValue::Long(id)]).map_err(|_| failed)?;
                Ok(())
            })
        }

        fn file(&self, operation_id: &str) -> Result<PathBuf, String> {
            let failed = "Brak pamięci zewnętrznej aplikacji";
            with_class(failed, |env, context, class| {
                let id = env.new_string(operation_id)?;
                let path = env.call_static_method(class, jni::jni_str!("file"),
                    jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)Ljava/lang/String;"),
                    &[JValue::Object(context), JValue::Object(id.as_ref())]).map_err(|_| failed)?.l()?;
                Ok(PathBuf::from(object_to_string(env, path)?))
            })
        }
    }
}
#[cfg(target_os = "android")]
pub(crate) use android::AndroidApkDownloads;

/// Outer `None` = unreadable, `Some(None)` = Android no longer knows the download.
fn parse_state(raw: &str) -> Option<Option<(i32, u64, i32)>> {
    if raw == "missing" { return Some(None); }
    let mut parts = raw.split(',');
    let state = (parts.next()?.parse().ok()?, parts.next()?.parse::<i64>().ok()?.max(0) as u64,
        parts.next()?.parse().ok()?);
    parts.next().is_none().then_some(Some(state))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use std::collections::VecDeque;
    use std::fs;

    const ID: &str = "0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f";
    const FAST: Limits = Limits { poll: Duration::ZERO, retrying: Duration::ZERO, watching: Duration::from_secs(60) };

    /// Each started download plays its script of states; the last one repeats.
    struct Fake {
        file: PathBuf,
        scripts: RefCell<VecDeque<(Vec<u8>, Vec<Option<(i32, u64, i32)>>)>>,
        current: RefCell<VecDeque<Option<(i32, u64, i32)>>>,
        log: RefCell<Vec<String>>,
    }
    impl ApkDownloads for Fake {
        fn start(&self, url: &str, _: &str, _: &str) -> Result<i64, String> {
            self.log.borrow_mut().push(url.into());
            let (content, states) = self.scripts.borrow_mut().pop_front().ok_or("odmowa")?;
            fs::write(&self.file, content).unwrap();
            *self.current.borrow_mut() = states.into();
            Ok(1)
        }
        fn query(&self, _: i64) -> Result<Option<(i32, u64, i32)>, String> {
            let mut states = self.current.borrow_mut();
            Ok(if states.len() > 1 { states.pop_front().unwrap() } else { states[0] })
        }
        fn remove(&self, _: i64) -> Result<(), String> {
            self.log.borrow_mut().push("remove".into());
            fs::remove_file(&self.file).map_err(|e| e.to_string())
        }
        fn file(&self, _: &str) -> Result<PathBuf, String> { Ok(self.file.clone()) }
    }

    type Script = (Vec<u8>, Vec<Option<(i32, u64, i32)>>);
    struct Outcome { result: Result<(), Halt>, log: Vec<String>, progress: Vec<(u64, bool)>, staged: bool, left: bool }

    fn run(name: &str, limits: &Limits, scripts: Vec<Script>) -> Outcome {
        use sha2::{Digest, Sha256};
        let root = std::env::temp_dir().join(format!("arena-apk-dm-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let candidate = ApkCandidate { name: "a.apk".into(), download_url: String::new(), size: 2048,
            expected_sha256: crate::hexfmt::hex(Sha256::digest(good())) };
        let dm = Fake { file: root.join("external.apk"), scripts: RefCell::new(scripts.into()),
            current: Default::default(), log: Default::default() };
        let (target, mut progress) = (root.join("private.apk"), Vec::new());
        let result = tauri::async_runtime::block_on(fetch(&dm, &["github", "mirror"], ID, &candidate, &target, limits,
            |bytes, waiting| progress.push((bytes, waiting))));
        let staged = fs::read(&target).is_ok_and(|bytes| bytes == good());
        assert!(!target.with_extension("apk.partial").exists());
        let outcome = Outcome { result, log: dm.log.take(), progress, staged, left: dm.file.exists() };
        fs::remove_dir_all(&root).unwrap();
        outcome
    }
    fn good() -> Vec<u8> { vec![7u8; 2048] }

    #[test]
    fn a_finished_download_becomes_a_private_verified_copy() {
        let o = run("ok", &FAST, vec![(good(), vec![Some((2, 10, 0)), Some((PAUSED, 10, 2)), Some((SUCCESSFUL, 2048, 0))])]);
        assert_eq!(o.result, Ok(()));
        assert!(o.staged && !o.left);
        assert_eq!(o.log, ["github", "remove"]);
        // Waiting for a network is shown, not treated as a failure.
        assert_eq!(o.progress, [(10, false), (10, true), (2048, false)]);
    }

    #[test]
    fn a_failing_or_wrong_source_is_dropped_for_the_mirror() {
        for (name, first) in [
            ("failed", (vec![], vec![Some((FAILED, 0, 403))])),
            ("retrying", (vec![], vec![Some((PAUSED, 0, WAITING_TO_RETRY))])),
            ("damaged", (vec![8u8; 2048], vec![Some((SUCCESSFUL, 2048, 0))])),
            ("short", (vec![7u8; 2000], vec![Some((SUCCESSFUL, 2000, 0))])),
            ("long", (vec![7u8; 4096], vec![Some((2, 4096, 0))])),
        ] {
            let o = run(name, &FAST, vec![first, (good(), vec![Some((SUCCESSFUL, 2048, 0))])]);
            assert_eq!(o.result, Ok(()), "{name}");
            assert!(o.staged && !o.left, "{name}");
            assert_eq!(o.log, ["github", "remove", "mirror", "remove"], "{name}");
        }
    }

    #[test]
    fn without_a_working_system_download_the_caller_may_use_its_own() {
        let o = run("none", &FAST, vec![]);
        assert_eq!(o.result, Err(Halt::Source("odmowa; odmowa".into())));
        assert!(!o.staged);
    }

    #[test]
    fn a_cancelled_or_still_running_download_stops_without_another_source() {
        let o = run("cancelled", &FAST, vec![(vec![], vec![Some((2, 10, 0)), None])]);
        assert_eq!(o.result, Err(Halt::Stop("Pobieranie anulowane".into())));
        assert_eq!(o.log, ["github"]);
        let brief = Limits { watching: Duration::ZERO, ..FAST };
        let o = run("running", &brief, vec![(vec![], vec![Some((PAUSED, 10, 2))])]);
        assert!(matches!(o.result, Err(Halt::Stop(_))));
        // The system keeps the unfinished download for the next attempt.
        assert_eq!(o.log, ["github"]);
        assert!(o.left);
    }

    #[test]
    fn reads_only_the_exact_state_text() {
        assert_eq!(parse_state("8,2048,0"), Some(Some((8, 2048, 0))));
        assert_eq!(parse_state("1,-1,0"), Some(Some((1, 0, 0))));
        assert_eq!(parse_state("missing"), Some(None));
        for raw in ["", "8", "8,1", "8,1,0,0", "a,1,0"] { assert_eq!(parse_state(raw), None, "{raw}"); }
    }
}
