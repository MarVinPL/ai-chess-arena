//! Issue #487: local notification center of the Android Worker.
//!
//! A presentation-only history of facts the app has already observed. It never
//! starts a request, never decides about jobs, STOP/ACK, leases, checkpoints or
//! updates, and a failure here never changes the result of the operation it
//! describes. Entries hold closed codes and bounded numbers only: no free text,
//! tokens, URLs, paths or positions.
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    path::PathBuf,
};

pub(crate) const AGE_MS: u64 = 30 * 24 * 60 * 60 * 1000;
pub(crate) const MAX_ENTRIES: usize = 500;
const MAX_DOCUMENT: usize = 512 * 1024;
/// Histories of separate Arena/Worker identities kept side by side.
const MAX_SCOPES: usize = 8;
/// Exact roundtrip through WebView JSON numbers.
const MAX_JS: u64 = (1 << 53) - 1;
const UNAVAILABLE: &str = "Historia powiadomień jest niedostępna";
const CONFLICT: &str = "Lista powiadomień zmieniła się, odczytaj ją ponownie";

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Category { Connection, Jobs, Models, Updates }

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Severity { Info, Warning, Error }

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Kind {
    ConnectionLost,
    ConnectionRecovered,
    /// The phone stopped taking jobs after a local error.
    JobsStoppedByError,
    /// The Arena confirmed the receipt of the signed STOP report.
    StopAcknowledged,
    ModelTransferStarted,
    /// Downloaded and SHA-256 verified; a full transfer alone is never this.
    ModelVerified,
    ModelFailed,
    /// The Qwen4 (nord) pack: many files, straight from Hugging Face.
    PackTransferStarted,
    /// Every file of the pack is downloaded and SHA-256 verified.
    PackVerified,
    PackFailed,
    /// Downloaded APK with a verified signature, package and versionCode.
    UpdateVerified,
    /// Package Manager reports the target version after restart.
    UpdateInstalled,
    UpdateNotInstalled,
    UpdateFailed,
}

impl Kind {
    pub(crate) fn category(self) -> Category {
        match self {
            Self::ConnectionLost | Self::ConnectionRecovered => Category::Connection,
            Self::JobsStoppedByError | Self::StopAcknowledged => Category::Jobs,
            Self::ModelTransferStarted | Self::ModelVerified | Self::ModelFailed
                | Self::PackTransferStarted | Self::PackVerified | Self::PackFailed => Category::Models,
            Self::UpdateVerified | Self::UpdateInstalled | Self::UpdateNotInstalled
                | Self::UpdateFailed => Category::Updates,
        }
    }
    pub(crate) fn severity(self) -> Severity {
        match self {
            Self::ConnectionLost | Self::UpdateNotInstalled => Severity::Warning,
            Self::JobsStoppedByError | Self::ModelFailed | Self::PackFailed
                | Self::UpdateFailed => Severity::Error,
            _ => Severity::Info,
        }
    }
    /// End of a Qwen4 pack download; "Przerwij" by the person is not an event.
    pub(crate) fn pack_outcome(result: &Result<(), String>) -> Option<Self> {
        match result {
            Ok(()) => Some(Self::PackVerified),
            Err(e) if crate::android_nord_pack::interrupted(e) => None,
            Err(_) => Some(Self::PackFailed),
        }
    }
    /// A confirmed end of one operation: hearing it again is a replay, not news.
    fn settled(self) -> bool {
        matches!(self, Self::StopAcknowledged | Self::ModelVerified | Self::PackVerified | Self::UpdateVerified
            | Self::UpdateInstalled | Self::UpdateNotInstalled)
    }
}

/// One observation. `stream` is a stable, non-secret identifier of the
/// operation; only its hash is stored.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) struct Notice {
    pub(crate) kind: Kind,
    pub(crate) stream: String,
    pub(crate) bytes: Option<u64>,
    pub(crate) version_code: Option<u64>,
}

impl Notice {
    pub(crate) fn new(kind: Kind, stream: &str) -> Self {
        Self { kind, stream: stream.to_owned(), bytes: None, version_code: None }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    id: String,
    kind: Kind,
    at_ms: u64,
    count: u32,
    read: bool,
    bytes: Option<u64>,
    version_code: Option<u64>,
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Muted { connection: bool, jobs: bool, models: bool, updates: bool }

impl Muted {
    fn slot(&mut self, category: Category) -> &mut bool {
        match category {
            Category::Connection => &mut self.connection,
            Category::Jobs => &mut self.jobs,
            Category::Models => &mut self.models,
            Category::Updates => &mut self.updates,
        }
    }
}

/// Entries are kept newest first in the order they were observed, so a wrong
/// phone clock cannot reorder them.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Document {
    schema_version: u8,
    scope: String,
    revision: u64,
    truncated: bool,
    muted: Muted,
    entries: Vec<Entry>,
}

fn digest(parts: &[&str]) -> String {
    let mut hash = Sha256::new();
    for part in parts {
        hash.update((part.len() as u64).to_be_bytes());
        hash.update(part.as_bytes());
    }
    crate::hexfmt::hex(hash.finalize())
}

/// Hash of the canonical Arena origin and Worker ID, under the credential rules.
pub(crate) fn scope(server: &str, worker_id: &str) -> Result<String, String> {
    let origin = crate::credential_vault::coordinator_url(server)?.origin().ascii_serialization();
    if !(8..=96).contains(&worker_id.len())
        || !worker_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        return Err("Nieprawidłowy identyfikator Workera".into());
    }
    Ok(digest(&["arena.worker.notifications.v1", &origin, worker_id]))
}

impl Document {
    fn empty(scope: &str) -> Self {
        Self { schema_version: 1, scope: scope.into(), revision: 0, truncated: false,
            muted: Muted::default(), entries: Vec::new() }
    }

    fn valid(&self, scope: &str) -> bool {
        let mut ids = std::collections::BTreeSet::new();
        self.schema_version == 1 && self.scope == scope && self.revision <= MAX_JS
            && self.entries.len() <= MAX_ENTRIES
            && self.entries.iter().all(|e| e.id.len() == 64
                && e.id.bytes().all(|b| b.is_ascii_hexdigit()) && ids.insert(&e.id)
                && e.count > 0 && e.at_ms <= MAX_JS
                && e.bytes.is_none_or(|v| v <= MAX_JS) && e.version_code.is_none_or(|v| v <= MAX_JS))
    }

    fn expire(&mut self, now: u64) {
        self.entries.retain(|e| now.saturating_sub(e.at_ms) < AGE_MS);
    }

    /// Returns false when nothing new was learned.
    fn add(&mut self, notice: &Notice, now: u64) -> bool {
        self.expire(now);
        let id = digest(&[&self.scope, &serde_json::to_string(&notice.kind).unwrap_or_default(), &notice.stream]);
        let mut count = 1;
        if let Some(at) = self.entries.iter().position(|e| e.id == id) {
            if notice.kind.settled() { return false; }
            count = self.entries.remove(at).count.saturating_add(1);
        }
        self.entries.insert(0, Entry { id, kind: notice.kind, at_ms: now, count, read: false,
            bytes: notice.bytes.filter(|v| *v <= MAX_JS),
            version_code: notice.version_code.filter(|v| *v <= MAX_JS) });
        if self.entries.len() > MAX_ENTRIES {
            self.entries.truncate(MAX_ENTRIES);
            self.truncated = true;
        }
        true
    }

    fn view(&self) -> serde_json::Value {
        serde_json::json!({
            "state": "ok", "revision": self.revision, "truncated": self.truncated,
            "muted": self.muted,
            "entries": self.entries.iter().map(|e| serde_json::json!({
                "id": e.id, "kind": e.kind, "category": e.kind.category(),
                "severity": e.kind.severity(), "at_ms": e.at_ms, "count": e.count,
                "read": e.read, "bytes": e.bytes, "version_code": e.version_code,
            })).collect::<Vec<_>>(),
        })
    }
}

fn unavailable<T>(_: T) -> String { UNAVAILABLE.into() }

/// Dedicated app-private directory. One process, serialized by `LOCK`.
pub(crate) struct Store { root: PathBuf }
static LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

impl Store {
    pub(crate) fn new(root: PathBuf) -> Self { Self { root } }

    fn record(&self, scope: &str) -> PathBuf { self.root.join(format!("{scope}.json")) }

    /// Only our own names; anything else in the directory is never touched.
    fn records(&self) -> Result<Vec<PathBuf>, String> {
        let entries = match fs::read_dir(&self.root) {
            Ok(entries) => entries,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
            Err(e) => return Err(unavailable(e)),
        };
        let mut found = Vec::new();
        for entry in entries {
            let entry = entry.map_err(unavailable)?;
            let name = entry.file_name();
            let Some(stem) = name.to_str().and_then(|n| n.strip_suffix(".json").or_else(|| n.strip_suffix(".next"))) else { continue };
            if stem.len() == 64 && stem.bytes().all(|b| b.is_ascii_hexdigit()) { found.push(entry.path()); }
        }
        Ok(found)
    }

    fn check_root(&self) -> Result<(), String> {
        let meta = fs::symlink_metadata(&self.root).map_err(unavailable)?;
        if !meta.is_dir() || meta.mode() & 0o077 != 0 { return Err(UNAVAILABLE.into()); }
        Ok(())
    }

    fn load(&self, scope: &str) -> Result<Document, String> {
        match fs::symlink_metadata(&self.root) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Document::empty(scope)),
            _ => self.check_root()?,
        }
        let file = match OpenOptions::new().read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(self.record(scope)) {
            Ok(file) => file,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Document::empty(scope)),
            Err(e) => return Err(unavailable(e)),
        };
        if !file.metadata().map_err(unavailable)?.is_file() { return Err(UNAVAILABLE.into()); }
        let mut raw = Vec::new();
        file.take(MAX_DOCUMENT as u64 + 1).read_to_end(&mut raw).map_err(unavailable)?;
        if raw.len() > MAX_DOCUMENT { return Err(UNAVAILABLE.into()); }
        // Unreadable history is reported, never silently shown as an empty one.
        let document: Document = serde_json::from_slice(&raw).map_err(unavailable)?;
        if !document.valid(scope) { return Err(UNAVAILABLE.into()); }
        Ok(document)
    }

    /// The previous record stays valid until the rename, so an app killed
    /// half way loses at most the newest entry.
    fn save(&self, document: &mut Document) -> Result<(), String> {
        document.revision = document.revision.checked_add(1).filter(|r| *r <= MAX_JS).ok_or(UNAVAILABLE)?;
        let raw = serde_json::to_vec(document).map_err(unavailable)?;
        if raw.len() > MAX_DOCUMENT { return Err(UNAVAILABLE.into()); }
        if fs::symlink_metadata(&self.root).is_err() {
            fs::DirBuilder::new().mode(0o700).create(&self.root).map_err(unavailable)?;
        }
        self.check_root()?;
        let record = self.record(&document.scope);
        if !record.exists()
            && self.records()?.iter().filter(|p| p.extension().is_some_and(|x| x == "json")).count() >= MAX_SCOPES
        {
            return Err(UNAVAILABLE.into());
        }
        let next = record.with_extension("next");
        // Leftover of an interrupted write; it was never adopted.
        let _ = fs::remove_file(&next);
        let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600)
            .custom_flags(libc::O_NOFOLLOW).open(&next).map_err(unavailable)?;
        file.write_all(&raw).and_then(|_| file.sync_all()).map_err(unavailable)?;
        drop(file);
        fs::rename(&next, &record).map_err(unavailable)?;
        File::open(&self.root).and_then(|d| d.sync_all()).map_err(unavailable)
    }

    /// Reading never writes: expired entries are only left out of the answer.
    pub(crate) fn view(&self, scope: &str, now: u64) -> Result<serde_json::Value, String> {
        let _guard = LOCK.lock().map_err(unavailable)?;
        let mut document = self.load(scope)?;
        document.expire(now);
        Ok(document.view())
    }

    pub(crate) fn add(&self, scope: &str, notice: &Notice, now: u64) -> Result<bool, String> {
        let _guard = LOCK.lock().map_err(unavailable)?;
        let mut document = self.load(scope)?;
        if !document.add(notice, now) { return Ok(false); }
        self.save(&mut document)?;
        Ok(true)
    }

    fn change(&self, scope: &str, revision: u64, change: impl FnOnce(&mut Document)) -> Result<(), String> {
        let _guard = LOCK.lock().map_err(unavailable)?;
        let mut document = self.load(scope)?;
        if document.revision != revision { return Err(CONFLICT.into()); }
        let before = document.clone();
        change(&mut document);
        if document == before { return Ok(()); }
        self.save(&mut document)
    }

    /// Marks exactly the entries the person has seen; a newer one stays unread
    /// because it changes the revision.
    pub(crate) fn mark_read(&self, scope: &str, revision: u64, ids: &[String]) -> Result<(), String> {
        self.change(scope, revision, |d| for e in &mut d.entries {
            if ids.contains(&e.id) { e.read = true; }
        })
    }

    /// Muting hides a category from the list and the counter; history stays.
    pub(crate) fn set_muted(&self, scope: &str, revision: u64, category: Category, muted: bool) -> Result<(), String> {
        self.change(scope, revision, |d| *d.muted.slot(category) = muted)
    }

    /// Explicit request of the person; also the way out of an unreadable
    /// history or too many identities.
    pub(crate) fn clear(&self) -> Result<(), String> {
        let _guard = LOCK.lock().map_err(unavailable)?;
        if !self.root.exists() { return Ok(()); }
        self.check_root()?;
        for path in self.records()? { fs::remove_file(path).map_err(unavailable)?; }
        File::open(&self.root).and_then(|d| d.sync_all()).map_err(unavailable)
    }
}

/// Turns the results of the existing 8 s assignment poll into rare transitions.
/// The state must hold for 10 s of consecutive polls. The first state after a
/// start is only a baseline, and a long gap (screen off, sockets cut by the
/// system) starts the count again.
#[derive(Debug, Default)]
pub(crate) struct ConnectionWatch { known: Option<bool>, reported_lost: bool, since: Option<(bool, u64)>, last_ms: u64 }

impl ConnectionWatch {
    pub(crate) fn observe(&mut self, ok: bool, now: u64) -> Option<Kind> {
        let gap = now.checked_sub(self.last_ms).is_none_or(|d| d > 60_000);
        self.last_ms = now;
        let since = match self.since { Some((state, at)) if state == ok && !gap => at, _ => now };
        self.since = Some((ok, since));
        if now - since < 10_000 || self.known == Some(ok) { return None; }
        let first = self.known.replace(ok).is_none();
        if first { return None; }
        if ok {
            // "Recovered" only answers a loss that was actually shown.
            return std::mem::take(&mut self.reported_lost).then_some(Kind::ConnectionRecovered);
        }
        self.reported_lost = true;
        Some(Kind::ConnectionLost)
    }
}

/// An outage long enough to pick the phone up for. Polls may come only once a
/// minute while the app is hidden; a longer silence (the app slept) proves
/// nothing, so the count starts again.
#[derive(Debug, Default)]
pub(crate) struct OutageWatch { since: Option<u64>, last_ms: u64, told: bool }

const OUTAGE_MS: u64 = 3 * 60 * 1000;

impl OutageWatch {
    /// `Some(true)`: Android should be told; asked again until `told()`, so an
    /// outage that began on screen is still reported after the app is left.
    /// `Some(false)`: the connection is back and the notification is stale.
    pub(crate) fn observe(&mut self, ok: bool, now: u64) -> Option<bool> {
        let gap = now.checked_sub(self.last_ms).is_none_or(|d| d > 150_000);
        self.last_ms = now;
        if ok {
            self.since = None;
            return std::mem::take(&mut self.told).then_some(false);
        }
        if gap { self.since = None; }
        let since = *self.since.get_or_insert(now);
        (now - since >= OUTAGE_MS && !self.told).then_some(true)
    }

    pub(crate) fn told(&mut self) { self.told = true; }
}

#[cfg(target_os = "android")]
mod live {
    use super::*;
    use std::sync::{atomic::{AtomicBool, Ordering}, mpsc, Mutex, OnceLock};

    static APP: OnceLock<tauri::AppHandle> = OnceLock::new();
    static WATCH: Mutex<Option<(String, ConnectionWatch, OutageWatch)>> = Mutex::new(None);
    static JOBS_ALERT: AtomicBool = AtomicBool::new(false);

    pub(crate) fn store() -> Result<Store, String> {
        Ok(Store::new(crate::android_worker_token_store::journal_root()?.join("worker-notifications-v1")))
    }

    pub(crate) fn now_ms() -> Result<u64, String> { crate::android_update_coordinator::system_unix_ms() }

    /// The open page is told to read the local history again.
    pub(crate) fn attach(app: tauri::AppHandle) { let _ = APP.set(app); }

    /// Written by one background thread: the caller never waits for the disk
    /// and never learns about a failure. Call only after the credential of
    /// this server and Worker was opened.
    pub(crate) fn note(server: &str, worker_id: &str, notice: Notice) {
        static QUEUE: OnceLock<Option<mpsc::SyncSender<(String, Notice)>>> = OnceLock::new();
        let Ok(scope) = scope(server, worker_id) else { return };
        let queue = QUEUE.get_or_init(|| {
            let (tx, rx) = mpsc::sync_channel::<(String, Notice)>(64);
            std::thread::Builder::new().name("worker-notifications".into()).spawn(move || {
                for (scope, notice) in rx {
                    let added = store().and_then(|s| s.add(&scope, &notice, now_ms()?));
                    if added != Ok(true) { continue; }
                    if let Some(app) = APP.get() {
                        use tauri::Emitter;
                        let _ = app.emit("worker-notifications-changed", ());
                    }
                    match notice.kind {
                        Kind::JobsStoppedByError if crate::android_alerts::show(Category::Jobs) == Ok(true) =>
                            JOBS_ALERT.store(true, Ordering::Release),
                        Kind::UpdateVerified => { let _ = crate::android_alerts::show(Category::Updates); }
                        _ => {}
                    }
                }
            }).ok().map(|_| tx)
        });
        if let Some(queue) = queue { let _ = queue.try_send((scope, notice)); }
    }

    /// Off the caller's thread; a failure is never reported to it.
    fn alert_connection(lost: bool) {
        tauri::async_runtime::spawn_blocking(move || {
            if !lost { let _ = crate::android_alerts::clear(Category::Connection); return; }
            if crate::android_alerts::show(Category::Connection) == Ok(true) {
                if let Ok(mut watch) = WATCH.lock() {
                    if let Some((_, _, outage)) = watch.as_mut() { outage.told(); }
                }
            }
        });
    }

    /// Result of one existing authenticated poll; no request of its own.
    pub(crate) fn connection(server: &str, worker_id: &str, ok: bool) {
        let (Ok(scope), Ok(now)) = (scope(server, worker_id), now_ms()) else { return };
        let Ok(mut watch) = WATCH.lock() else { return };
        if watch.as_ref().is_none_or(|(known, _, _)| *known != scope) {
            *watch = Some((scope, ConnectionWatch::default(), OutageWatch::default()));
        }
        let Some((_, state, outage)) = watch.as_mut() else { return };
        let (change, alert) = (state.observe(ok, now), outage.observe(ok, now));
        drop(watch);
        if let Some(lost) = alert { alert_connection(lost); }
        if let Some(kind) = change { note(server, worker_id, Notice::new(kind, "connection")); }
    }

    /// Outcome of one local step of taking jobs.
    pub(crate) fn job_step(server: &str, worker_id: &str, outcome: &Result<serde_json::Value, String>) {
        // The credential of this identity must have been opened by the poll.
        let bound = scope(server, worker_id).ok()
            .is_some_and(|s| WATCH.lock().is_ok_and(|w| w.as_ref().is_some_and(|(known, _, _)| *known == s)));
        if !bound { return; }
        // Behind a hidden page this step is the only poll left.
        if let Ok(state) = outcome {
            connection(server, worker_id, state["state"] != "arena_unreachable");
            // Started again, for example from the panel.
            if JOBS_ALERT.swap(false, Ordering::AcqRel) {
                tauri::async_runtime::spawn_blocking(|| crate::android_alerts::clear(Category::Jobs));
            }
        }
        match outcome {
            Err(_) => note(server, worker_id, Notice::new(Kind::JobsStoppedByError, "jobs")),
            Ok(state) if state["state"] == "stop_report_delivered" => {
                let Ok(now) = now_ms() else { return };
                note(server, worker_id, Notice::new(Kind::StopAcknowledged, &format!("stop:{now}")));
            }
            Ok(_) => {}
        }
    }
}
#[cfg(target_os = "android")]
pub(crate) use live::*;

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, PermissionsExt};
    use std::sync::atomic::{AtomicUsize, Ordering};

    const NOW: u64 = AGE_MS * 2;

    struct Temp(PathBuf);
    impl Temp {
        fn new() -> Self {
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let path = std::env::temp_dir().join(format!("worker-notifications-{}-{}",
                std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
            let _ = fs::remove_dir_all(&path);
            Self(path)
        }
        fn store(&self) -> Store { Store::new(self.0.clone()) }
    }
    impl Drop for Temp { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }

    fn me() -> String { scope("https://arena.test", "worker_01").unwrap() }
    fn view(t: &Temp, scope: &str) -> serde_json::Value { t.store().view(scope, NOW).unwrap() }

    #[test]
    fn history_and_read_state_survive_a_restart() {
        let t = Temp::new();
        assert_eq!(view(&t, &me())["entries"], serde_json::json!([]));
        assert!(!t.0.exists(), "reading must not create anything");
        let mut verified = Notice::new(Kind::ModelVerified, "reservation-1");
        verified.bytes = Some(100_000_000);
        assert!(t.store().add(&me(), &verified, NOW).unwrap());
        let v = view(&t, &me());
        let e = &v["entries"][0];
        assert_eq!((e["kind"].as_str(), e["category"].as_str(), e["severity"].as_str()),
            (Some("model_verified"), Some("models"), Some("info")));
        assert_eq!((e["read"].as_bool(), e["bytes"].as_u64(), v["revision"].as_u64()), (Some(false), Some(100_000_000), Some(1)));
        t.store().mark_read(&me(), 1, &[e["id"].as_str().unwrap().into()]).unwrap();
        assert_eq!(view(&t, &me())["entries"][0]["read"], true);
        let raw = fs::read_to_string(t.store().record(&me())).unwrap();
        assert!(!raw.contains("reservation-1") && !raw.contains("arena.test") && !raw.contains("worker_01"));
        assert_eq!(fs::metadata(t.store().record(&me())).unwrap().mode() & 0o777, 0o600);
        assert_eq!(fs::metadata(&t.0).unwrap().mode() & 0o777, 0o700);
    }

    #[test]
    fn repeats_are_grouped_and_a_settled_replay_is_silent() {
        let t = Temp::new();
        let (s, me) = (t.store(), me());
        let lost = Notice::new(Kind::ConnectionLost, "connection");
        s.add(&me, &lost, NOW).unwrap();
        let id = view(&t, &me)["entries"][0]["id"].as_str().unwrap().to_owned();
        s.mark_read(&me, 1, &[id]).unwrap();
        s.add(&me, &Notice::new(Kind::ConnectionRecovered, "connection"), NOW + 1).unwrap();
        assert!(s.add(&me, &lost, NOW + 2).unwrap());
        let v = view(&t, &me);
        assert_eq!(v["entries"].as_array().unwrap().len(), 2);
        assert_eq!((v["entries"][0]["kind"].as_str(), v["entries"][0]["count"].as_u64(), v["entries"][0]["read"].as_bool()),
            (Some("connection_lost"), Some(2), Some(false)));
        let installed = Notice::new(Kind::UpdateInstalled, "operation-1");
        assert!(s.add(&me, &installed, NOW + 3).unwrap());
        assert!(!s.add(&me, &installed, NOW + 4).unwrap());
        assert!(s.add(&me, &Notice::new(Kind::UpdateInstalled, "operation-2"), NOW + 5).unwrap());
    }

    #[test]
    fn a_qwen4_pack_download_ends_as_checked_or_failed_but_a_pause_is_not_news() {
        assert_eq!(Kind::pack_outcome(&Ok(())), Some(Kind::PackVerified));
        assert_eq!(Kind::pack_outcome(&Err("Niezgodny SHA-256: a.gguf (usunięty, pobierz ponownie)".into())), Some(Kind::PackFailed));
        // Both texts of "Przerwij": between files and in the middle of SHA-256.
        assert_eq!(Kind::pack_outcome(&Err("Przerwano (pobrane pliki zostają)".into())), None);
        assert_eq!(Kind::pack_outcome(&Err("Przerwano".into())), None);
        for (kind, severity) in [(Kind::PackTransferStarted, Severity::Info),
            (Kind::PackVerified, Severity::Info), (Kind::PackFailed, Severity::Error)] {
            assert_eq!((kind.category(), kind.severity()), (Category::Models, severity));
        }
        assert!(Kind::PackVerified.settled() && !Kind::PackFailed.settled());
    }

    #[test]
    fn a_newer_entry_is_never_marked_read_by_an_old_screen() {
        let t = Temp::new();
        let failed = Notice::new(Kind::ModelFailed, "r1");
        t.store().add(&me(), &failed, NOW).unwrap();
        let id = view(&t, &me())["entries"][0]["id"].as_str().unwrap().to_owned();
        t.store().add(&me(), &failed, NOW + 1).unwrap();
        assert_eq!(t.store().mark_read(&me(), 1, &[id]).unwrap_err(), CONFLICT);
        assert_eq!(view(&t, &me())["entries"][0]["read"], false);
    }

    #[test]
    fn identities_are_isolated_and_bounded() {
        let t = Temp::new();
        let other = scope("https://other.test", "worker_01").unwrap();
        assert_ne!(other, me());
        assert_ne!(scope("https://arena.test", "worker_02").unwrap(), me());
        assert_eq!(scope("https://arena.test/", "worker_01").unwrap(), me());
        assert!(scope("http://arena.test", "worker_01").is_err());
        assert!(scope("https://arena.test", "short").is_err());
        let notice = Notice::new(Kind::ModelFailed, "r1");
        t.store().add(&me(), &notice, NOW).unwrap();
        assert_eq!(view(&t, &other)["entries"], serde_json::json!([]));
        fs::copy(t.store().record(&me()), t.store().record(&other)).unwrap();
        assert!(t.store().view(&other, NOW).is_err(), "a record of another identity is not adopted");
        for i in 0..MAX_SCOPES - 2 {
            t.store().add(&scope("https://arena.test", &format!("worker_1{i}")).unwrap(), &notice, NOW).unwrap();
        }
        assert!(t.store().add(&scope("https://arena.test", "worker_99").unwrap(), &notice, NOW).is_err());
        assert!(t.store().add(&me(), &notice, NOW).unwrap());
    }

    #[test]
    fn retention_is_bounded_by_age_and_count() {
        let mut d = Document::empty(&me());
        for i in 0..=MAX_ENTRIES { d.add(&Notice::new(Kind::ModelFailed, &i.to_string()), NOW + i as u64); }
        assert_eq!(d.entries.len(), MAX_ENTRIES);
        assert!(d.truncated && d.valid(&me()));
        assert!(serde_json::to_vec(&d).unwrap().len() < MAX_DOCUMENT);
        assert_eq!(d.entries[0].at_ms, NOW + MAX_ENTRIES as u64);
        d.add(&Notice::new(Kind::ModelFailed, "new"), NOW + AGE_MS * 2);
        assert_eq!(d.entries.len(), 1);
        // A clock moved back neither erases nor reorders the history.
        d.add(&Notice::new(Kind::ModelFailed, "clock"), 5);
        assert_eq!((d.entries.len(), d.entries[0].at_ms), (2, 5));
    }

    #[test]
    fn muting_keeps_history_and_other_categories() {
        let t = Temp::new();
        t.store().add(&me(), &Notice::new(Kind::ConnectionLost, "connection"), NOW).unwrap();
        t.store().set_muted(&me(), 1, Category::Connection, true).unwrap();
        let v = view(&t, &me());
        assert_eq!(v["muted"], serde_json::json!({"connection": true, "jobs": false, "models": false, "updates": false}));
        assert_eq!((v["entries"].as_array().unwrap().len(), v["entries"][0]["read"].as_bool()), (1, Some(false)));
        assert_eq!(t.store().set_muted(&me(), 1, Category::Jobs, true).unwrap_err(), CONFLICT);
    }

    #[test]
    fn interrupted_write_keeps_the_previous_history() {
        let t = Temp::new();
        t.store().add(&me(), &Notice::new(Kind::ModelFailed, "r1"), NOW).unwrap();
        fs::write(t.store().record(&me()).with_extension("next"), b"{\"half").unwrap();
        assert_eq!(view(&t, &me())["entries"].as_array().unwrap().len(), 1);
        t.store().add(&me(), &Notice::new(Kind::ModelFailed, "r2"), NOW).unwrap();
        assert_eq!(view(&t, &me())["entries"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn damaged_history_is_reported_and_only_an_explicit_clear_removes_it() {
        let t = Temp::new();
        let notice = Notice::new(Kind::ModelFailed, "r1");
        t.store().add(&me(), &notice, NOW).unwrap();
        let record = t.store().record(&me());
        let good = fs::read_to_string(&record).unwrap();
        for bad in ["corrupt".to_owned(), good.replacen("\"schema_version\":1", "\"schema_version\":2", 1),
            good.replacen('{', "{\"extra\":1,", 1), good.replacen('{', "{\"schema_version\":1,", 1),
            good.replacen("model_failed", "something_else", 1), good.replacen("\"count\":1", "\"count\":0", 1)] {
            assert_ne!(bad, good);
            fs::write(&record, &bad).unwrap();
            assert!(t.store().view(&me(), NOW).is_err(), "{bad}");
            assert!(t.store().add(&me(), &notice, NOW).is_err());
            assert_eq!(fs::read_to_string(&record).unwrap(), bad);
        }
        fs::write(t.0.join("unrelated"), b"x").unwrap();
        t.store().clear().unwrap();
        assert!(!record.exists() && t.0.join("unrelated").exists());
        assert!(t.store().add(&me(), &notice, NOW).unwrap());
    }

    #[test]
    fn links_and_open_directories_are_refused() {
        let t = Temp::new();
        let notice = Notice::new(Kind::ModelFailed, "r1");
        t.store().add(&me(), &notice, NOW).unwrap();
        let record = t.store().record(&me());
        let target = t.0.join("target");
        fs::rename(&record, &target).unwrap();
        symlink(&target, &record).unwrap();
        assert!(t.store().view(&me(), NOW).is_err());
        fs::remove_file(&record).unwrap();
        fs::rename(&target, &record).unwrap();
        fs::set_permissions(&t.0, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(t.store().view(&me(), NOW).is_err());
        assert!(t.store().clear().is_err());
    }

    #[test]
    fn connection_changes_need_ten_seconds_of_consecutive_polls() {
        let mut w = ConnectionWatch::default();
        let mut at = 1_000_000;
        let mut poll = |w: &mut ConnectionWatch, ok, step| { at += step; w.observe(ok, at) };
        // Baseline, then one failed poll that heals: silence.
        for ok in [true, true, true, false, true, true, true] { assert_eq!(poll(&mut w, ok, 8000), None); }
        assert_eq!(poll(&mut w, false, 8000), None);
        assert_eq!(poll(&mut w, false, 8000), None);
        assert_eq!(poll(&mut w, false, 8000), Some(Kind::ConnectionLost));
        assert_eq!(poll(&mut w, false, 8000), None);
        for _ in 0..2 { assert_eq!(poll(&mut w, true, 8000), None); }
        assert_eq!(poll(&mut w, true, 8000), Some(Kind::ConnectionRecovered));
        // Failures around a long pause of the app are not one long outage.
        assert_eq!(poll(&mut w, false, 8000), None);
        assert_eq!(poll(&mut w, false, 3_600_000), None);
        assert_eq!(poll(&mut w, true, 8000), None);
    }

    #[test]
    fn a_long_outage_is_told_once_and_taken_back() {
        let mut w = OutageWatch::default();
        let mut at = 1_000_000;
        let mut poll = |w: &mut OutageWatch, ok, step| { at += step; w.observe(ok, at) };
        // A minute between polls of a hidden app is still one outage.
        for _ in 0..3 { assert_eq!(poll(&mut w, false, 60_000), None); }
        assert_eq!(poll(&mut w, false, 60_000), Some(true));
        // Not shown because the app was on screen: asked again.
        assert_eq!(poll(&mut w, false, 7000), Some(true));
        w.told();
        assert_eq!(poll(&mut w, false, 7000), None);
        assert_eq!(poll(&mut w, true, 7000), Some(false));
        assert_eq!(poll(&mut w, true, 7000), None);
        // Failures around a sleep are not one outage; one success ends it.
        assert_eq!(poll(&mut w, false, 7000), None);
        assert_eq!(poll(&mut w, false, 3_600_000), None);
        assert_eq!(poll(&mut w, false, 120_000), None);
        assert_eq!(poll(&mut w, true, 7000), None);
        assert_eq!(poll(&mut w, false, 120_000), None);
        // A clock moved back starts the count again.
        assert_eq!(w.observe(false, 5), None);
    }

    #[test]
    fn a_phone_started_offline_reports_no_recovery() {
        let mut w = ConnectionWatch::default();
        for i in 1..4 { assert_eq!(w.observe(false, i * 8000), None); }
        for i in 4..8 { assert_eq!(w.observe(true, i * 8000), None); }
    }

    #[test]
    fn missing_directory_is_not_followed_through_a_link() {
        let t = Temp::new();
        symlink("/nonexistent-worker-notifications", &t.0).unwrap();
        assert!(t.store().view(&me(), NOW).is_err());
        fs::remove_file(&t.0).unwrap();
    }
}
