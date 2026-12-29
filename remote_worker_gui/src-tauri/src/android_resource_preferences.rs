//! #398: desired local resource preferences, not applied limits or consent.
//! One app-process writer, app-private no-backup directory; no network or collector.
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
    sync::Mutex,
};

const MAX_DOCUMENT: usize = 4096;
// Exact roundtrip through WebView JSON numbers, without rounding bytes.
const MAX_BYTES: u64 = (1u64 << 53) - 1;
const MAX_CONTEXT_OR_THREADS: u32 = i32::MAX as u32;
const UNAVAILABLE: &str = "Preferencje niedostępne lub zapis niepewny";
const INVALID: &str = "Nieprawidłowe preferencje zasobów";
const CONFLICT: &str = "Rewizja preferencji zmieniła się; odczytaj ponownie";

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    tag = "state",
    content = "value",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub(crate) enum Preference<T> {
    #[default]
    Unknown,
    NotConfigured,
    Configured(T),
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Limits {
    pub(crate) ram_reserve_bytes: Preference<u64>,
    pub(crate) disk_reserve_bytes: Preference<u64>,
    pub(crate) max_execution_ram_bytes: Preference<u64>,
    pub(crate) max_context_size: Preference<u32>,
    pub(crate) max_threads: Preference<u32>,
    pub(crate) min_battery_percent: Preference<u8>,
    pub(crate) max_thermal_status: Preference<u8>,
    pub(crate) require_charging: Preference<bool>,
}

impl Limits {
    /// A limit nobody has set (unknown) behaves as the safe default, field by
    /// field (#910, #923): the disk reserve becomes 3 GB, the RAM reserve 0 (the
    /// 512 MiB floor still applies), and optional limits stay off. A reserve
    /// saved as "not configured" gets the same default: it means no extra
    /// operator reserve, and it must not block preparing a model. Other explicit values
    /// are left exactly as saved.
    fn or_defaults(self) -> Self {
        fn reserve(value: Preference<u64>, default: u64) -> Preference<u64> {
            match value {
                Preference::Unknown | Preference::NotConfigured => Preference::Configured(default),
                chosen => chosen,
            }
        }
        fn optional<T>(value: Preference<T>) -> Preference<T> {
            match value {
                Preference::Unknown => Preference::NotConfigured,
                chosen => chosen,
            }
        }
        Self {
            ram_reserve_bytes: reserve(self.ram_reserve_bytes, 0),
            disk_reserve_bytes: reserve(
                self.disk_reserve_bytes,
                crate::android_model_cache::DEFAULT_FREE_RESERVE_BYTES,
            ),
            max_execution_ram_bytes: optional(self.max_execution_ram_bytes),
            max_context_size: optional(self.max_context_size),
            max_threads: optional(self.max_threads),
            min_battery_percent: optional(self.min_battery_percent),
            max_thermal_status: optional(self.max_thermal_status),
            require_charging: optional(self.require_charging),
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct DesiredPreferences {
    local_monitoring: bool,
    limits: Limits,
}
// Serde structs also accept positional sequences. Require the exact object
// shapes before typed decoding; decode the ORIGINAL JSON afterwards so that
// duplicate keys are rejected rather than collapsed by this shape check.
fn exact_keys(value: &serde_json::Value, keys: &[&str]) -> bool {
    value
        .as_object()
        .is_some_and(|obj| obj.len() == keys.len() && keys.iter().all(|key| obj.contains_key(*key)))
}
const LIMIT_KEYS: &[&str] = &[
    "ram_reserve_bytes",
    "disk_reserve_bytes",
    "max_execution_ram_bytes",
    "max_context_size",
    "max_threads",
    "min_battery_percent",
    "max_thermal_status",
    "require_charging",
];
fn desired_shape(value: &serde_json::Value) -> bool {
    exact_keys(value, &["local_monitoring", "limits"])
        && exact_keys(&value["limits"], LIMIT_KEYS)
        && LIMIT_KEYS.iter().all(|key| {
            let item = &value["limits"][*key];
            match item.get("state").and_then(serde_json::Value::as_str) {
                Some("configured") => exact_keys(item, &["state", "value"]),
                Some("not_configured" | "unknown") => exact_keys(item, &["state"]),
                _ => false,
            }
        })
}
impl DesiredPreferences {
    fn validate(&self) -> Result<(), String> {
        use Preference::Configured;
        for value in [
            &self.limits.ram_reserve_bytes,
            &self.limits.disk_reserve_bytes,
            &self.limits.max_execution_ram_bytes,
        ] {
            if matches!(value, Configured(v) if *v > MAX_BYTES) {
                return Err(INVALID.into());
            }
        }
        // Zero byte ceiling explicitly prohibits positive execution demand.
        // Zero threads or context is not a valid configuration.
        for value in [&self.limits.max_context_size, &self.limits.max_threads] {
            if matches!(value, Configured(v) if *v == 0 || *v > MAX_CONTEXT_OR_THREADS) {
                return Err(INVALID.into());
            }
        }
        if matches!(self.limits.min_battery_percent, Configured(v) if v > 100)
            || matches!(self.limits.max_thermal_status, Configured(v) if v > 6)
        {
            return Err(INVALID.into());
        }
        Ok(())
    }
    fn parse(document: &str) -> Result<Self, String> {
        if document.len() > MAX_DOCUMENT {
            return Err(INVALID.into());
        }
        let shape: serde_json::Value = serde_json::from_str(document).map_err(|_| INVALID)?;
        if !desired_shape(&shape) {
            return Err(INVALID.into());
        }
        // Decode the original string, not a Value that can collapse duplicate keys.
        let value: Self = serde_json::from_str(document).map_err(|_| INVALID)?;
        value.validate()?;
        Ok(value)
    }
}

/// #912: limits suggested in the panel, checked as strictly as a local save. Only
/// known keys, each in range or explicitly not configured; nothing is saved here.
pub(crate) fn checked_proposal(limits: &serde_json::Value) -> Result<serde_json::Value, String> {
    let proposed = limits.as_object().filter(|map| !map.is_empty()).ok_or(INVALID)?;
    if proposed.iter().any(|(key, item)| {
        !LIMIT_KEYS.contains(&key.as_str()) || item["state"].as_str() == Some("unknown")
    }) {
        return Err(INVALID.into());
    }
    let mut all = serde_json::to_value(Limits::default()).map_err(|_| INVALID)?;
    for (key, item) in proposed {
        all[key.as_str()] = item.clone();
    }
    let document = serde_json::json!({"local_monitoring": false, "limits": all});
    DesiredPreferences::parse(&document.to_string())?;
    Ok(limits.clone())
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct LocalResourcePreferences {
    schema_version: u32,
    preferences_revision: String,
    // Initialization is the one-time migration marker. No legacy values are
    // retained in the record and no sharing or credential state is stored.
    legacy_monitoring_migration_complete: bool,
    background_enabled: bool,
    desired: DesiredPreferences,
}
fn valid_revision(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
impl LocalResourcePreferences {
    fn validate(&self) -> Result<(), String> {
        if self.schema_version != 1
            || !valid_revision(&self.preferences_revision)
            || !self.legacy_monitoring_migration_complete
            || self.background_enabled
        {
            return Err(INVALID.into());
        }
        self.desired.validate()
    }
    fn new(desired: DesiredPreferences) -> Result<Self, String> {
        desired.validate()?;
        Ok(Self {
            schema_version: 1,
            preferences_revision: crate::android_update_coordinator::random_nonce()?,
            legacy_monitoring_migration_complete: true,
            background_enabled: false,
            desired,
        })
    }
}

// Read-only projection. Neither a saved preference nor an empty store proves
// any applied limit. Missing or unknown states never imply no restriction.
#[derive(Debug, Serialize)]
pub(crate) struct PreferencesView {
    state: &'static str,
    record: Option<LocalResourcePreferences>,
    background_supported: bool,
    enforcement: &'static str,
}
impl PreferencesView {
    fn new(record: Option<LocalResourcePreferences>) -> Self {
        Self {
            state: if record.is_some() {
                "saved"
            } else {
                "uninitialized"
            },
            record,
            background_supported: false,
            enforcement: "not_verified",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Point {
    IntentCreate,
    IntentSync,
    StageCreate,
    StageWrite,
    StageSync,
    Rename,
    DirectorySync,
    Readback,
    IntentRemove,
    FinalSync,
}

fn unavailable<T>(_: T) -> &'static str {
    UNAVAILABLE
}
fn absent(path: &Path) -> Result<bool, String> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(false),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(true),
        Err(_) => Err(UNAVAILABLE.into()),
    }
}
fn read_record(path: &Path) -> Result<Option<LocalResourcePreferences>, String> {
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err(UNAVAILABLE.into()),
    };
    if !meta.file_type().is_file()
        || meta.mode() & 0o077 != 0
        || meta.nlink() != 1
        || meta.len() > MAX_DOCUMENT as u64
    {
        return Err(UNAVAILABLE.into());
    }
    let file = File::open(path).map_err(unavailable)?;
    // Reject a substituted file, and bound the read even if its length changes.
    let opened = file.metadata().map_err(unavailable)?;
    if !opened.is_file()
        || opened.dev() != meta.dev()
        || opened.ino() != meta.ino()
        || opened.mode() & 0o077 != 0
        || opened.nlink() != 1
    {
        return Err(UNAVAILABLE.into());
    }
    let mut bytes = Vec::new();
    file.take((MAX_DOCUMENT + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(unavailable)?;
    if bytes.len() > MAX_DOCUMENT {
        return Err(UNAVAILABLE.into());
    }
    let shape: serde_json::Value = serde_json::from_slice(&bytes).map_err(unavailable)?;
    if !exact_keys(
        &shape,
        &[
            "schema_version",
            "preferences_revision",
            "legacy_monitoring_migration_complete",
            "background_enabled",
            "desired",
        ],
    ) || !desired_shape(&shape["desired"])
    {
        return Err(UNAVAILABLE.into());
    }
    let record: LocalResourcePreferences = serde_json::from_slice(&bytes).map_err(unavailable)?;
    record.validate().map_err(unavailable)?;
    Ok(Some(record))
}
fn read_clean(path: &Path) -> Result<Option<LocalResourcePreferences>, String> {
    // Intent is durable before staged write and stays until the new record is
    // durable and read back. Never adopt a leftover transaction after restart.
    if !absent(&path.with_extension("intent"))? || !absent(&path.with_extension("next"))? {
        return Err(UNAVAILABLE.into());
    }
    read_record(path)
}
fn sync_dir(path: &Path) -> Result<(), String> {
    File::open(path.parent().ok_or(UNAVAILABLE)?)
        .and_then(|dir| dir.sync_all())
        .map_err(|_| UNAVAILABLE.into())
}
fn default_marker(path: &Path) -> std::path::PathBuf {
    path.with_extension("monitoring-default-on")
}
/// True exactly once per installation. The marker is durable before the record
/// changes, so a crash can only leave monitoring off, never undo a later "off".
fn claim_monitoring_default(path: &Path) -> Result<bool, String> {
    let marker = default_marker(path);
    if !absent(&marker)? {
        return Ok(false);
    }
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(marker)
        .and_then(|file| file.sync_all())
        .map_err(unavailable)?;
    sync_dir(path)?;
    Ok(true)
}
fn commit(
    path: &Path,
    record: &LocalResourcePreferences,
    mut before: impl FnMut(Point) -> Result<(), String>,
) -> Result<(), String> {
    record.validate()?;
    let bytes = serde_json::to_vec(record).map_err(unavailable)?;
    if bytes.len() > MAX_DOCUMENT {
        return Err(INVALID.into());
    }
    let intent = path.with_extension("intent");
    let next = path.with_extension("next");
    before(Point::IntentCreate)?;
    let marker = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&intent)
        .map_err(unavailable)?;
    before(Point::IntentSync)?;
    marker.sync_all().map_err(unavailable)?;
    sync_dir(path)?;
    before(Point::StageCreate)?;
    let mut stage = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&next)
        .map_err(unavailable)?;
    before(Point::StageWrite)?;
    stage.write_all(&bytes).map_err(unavailable)?;
    before(Point::StageSync)?;
    stage.sync_all().map_err(unavailable)?;
    drop(stage);
    before(Point::Rename)?;
    fs::rename(&next, path).map_err(unavailable)?;
    before(Point::DirectorySync)?;
    sync_dir(path)?;
    before(Point::Readback)?;
    if read_record(path)?.as_ref() != Some(record) {
        return Err(UNAVAILABLE.into());
    }
    before(Point::IntentRemove)?;
    fs::remove_file(intent).map_err(unavailable)?;
    before(Point::FinalSync)?;
    sync_dir(path)?;
    Ok(())
}

pub(crate) struct Store {
    // STOP/ACK never acquires this lock. Execution boundaries use try_lock,
    // never retain it across engine, network or transfer operations.
    uncertain: Mutex<bool>,
    generation: std::sync::atomic::AtomicU64,
}
#[derive(Clone, Debug)]
pub(crate) struct ExecutionPreferences {
    revision: String,
    generation: u64,
    pub(crate) limits: Limits,
}

impl ExecutionPreferences {
    pub(crate) fn revision(&self) -> &str {
        &self.revision
    }
    // Local generation fences even a failed/uncertain write. It is not
    // serialized as an unbounded JSON integer or used as runtime evidence.
    pub(crate) fn same_revision(&self, other: &Self) -> bool {
        self.revision == other.revision
            && self.generation == other.generation
            && self.limits == other.limits
    }
    #[cfg(test)]
    pub(crate) fn synthetic(revision: String, generation: u64, limits: Limits) -> Self {
        Self {
            revision,
            generation,
            limits,
        }
    }
}

impl Store {
    const fn new() -> Self {
        Self {
            uncertain: Mutex::new(false),
            generation: std::sync::atomic::AtomicU64::new(0),
        }
    }
    fn invalidate_execution(&self) -> Result<(), String> {
        // Called only while the writer holds uncertain. Use checked CAS
        // rather than the deprecated fetch_update, including overflow refusal.
        use std::sync::atomic::Ordering;
        let current = self.generation.load(Ordering::SeqCst);
        let next = current.checked_add(1).ok_or(UNAVAILABLE)?;
        self.generation
            .compare_exchange(current, next, Ordering::SeqCst, Ordering::SeqCst)
            .map(|_| ())
            .map_err(unavailable)
            .map_err(str::to_owned)
    }
    fn execution_snapshot(&self, path: &Path) -> Result<ExecutionPreferences, String> {
        let guard = self.uncertain.try_lock().map_err(unavailable)?;
        if *guard {
            return Err(UNAVAILABLE.into());
        }
        let record = read_clean(path)?.ok_or(UNAVAILABLE)?;
        Ok(ExecutionPreferences {
            revision: record.preferences_revision,
            generation: self.generation.load(std::sync::atomic::Ordering::SeqCst),
            limits: record.desired.limits.or_defaults(),
        })
    }
    fn verify_execution(
        &self,
        path: &Path,
        snapshot: &ExecutionPreferences,
        durable: bool,
    ) -> Result<(), String> {
        let guard = self.uncertain.try_lock().map_err(unavailable)?;
        if *guard
            || snapshot.generation != self.generation.load(std::sync::atomic::Ordering::SeqCst)
        {
            return Err(CONFLICT.into());
        }
        if durable {
            let current = read_clean(path)?.ok_or(UNAVAILABLE)?;
            if current.preferences_revision != snapshot.revision
                || current.desired.limits.or_defaults() != snapshot.limits
            {
                return Err(CONFLICT.into());
            }
        }
        Ok(())
    }
    fn read(&self, path: &Path) -> Result<PreferencesView, String> {
        let guard = self.uncertain.lock().map_err(unavailable)?;
        if *guard {
            return Err(UNAVAILABLE.into());
        }
        Ok(PreferencesView::new(read_clean(path)?))
    }
    fn initialize(
        &self,
        path: &Path,
        legacy_monitoring: Option<&str>,
    ) -> Result<PreferencesView, String> {
        self.initialize_with(path, legacy_monitoring, |_| Ok(()))
    }
    fn initialize_with(
        &self,
        path: &Path,
        legacy_monitoring: Option<&str>,
        before: impl FnMut(Point) -> Result<(), String>,
    ) -> Result<PreferencesView, String> {
        let mut guard = self.uncertain.lock().map_err(unavailable)?;
        if *guard {
            return Err(UNAVAILABLE.into());
        }
        let current = read_clean(path)?;
        let first_default = claim_monitoring_default(path)?;
        let desired = match current {
            // Saved by a version whose default was "off": turn it on once.
            Some(record) if first_default && !record.desired.local_monitoring => {
                DesiredPreferences {
                    local_monitoring: true,
                    limits: record.desired.limits,
                }
            }
            // Never override a later choice or reapply stale WebView state.
            Some(record) => return Ok(PreferencesView::new(Some(record))),
            None => DesiredPreferences {
                local_monitoring: legacy_monitoring != Some("0"),
                limits: Limits::default(),
            },
        };
        let record = LocalResourcePreferences::new(desired)?;
        self.invalidate_execution()?;
        if let Err(error) = commit(path, &record, before) {
            *guard = true;
            return Err(error);
        }
        Ok(PreferencesView::new(Some(record)))
    }
    #[cfg(test)]
    fn save(
        &self,
        path: &Path,
        expected: &str,
        document: &str,
        before: impl FnMut(Point) -> Result<(), String>,
    ) -> Result<PreferencesView, String> {
        self.save_with(path, expected, document, before, || Ok(()))
    }

    fn save_with(
        &self,
        path: &Path,
        expected: &str,
        document: &str,
        before: impl FnMut(Point) -> Result<(), String>,
        disarm: impl FnOnce() -> Result<(), String>,
    ) -> Result<PreferencesView, String> {
        if !valid_revision(expected) {
            return Err(INVALID.into());
        }
        let desired = DesiredPreferences::parse(document)?;
        let mut guard = self.uncertain.lock().map_err(unavailable)?;
        if *guard {
            return Err(UNAVAILABLE.into());
        }
        let current = read_clean(path)?.ok_or(CONFLICT)?;
        if current.preferences_revision != expected {
            return Err(CONFLICT.into());
        }
        let record = LocalResourcePreferences::new(desired)?;
        if record.preferences_revision == current.preferences_revision {
            return Err(UNAVAILABLE.into());
        }
        // Same lock as monitoring authorization: a new saved revision
        // cannot leave an older revision's monitoring permit active.
        self.invalidate_execution()?;
        disarm()?;
        if let Err(error) = commit(path, &record, before) {
            *guard = true;
            return Err(error);
        }
        Ok(PreferencesView::new(Some(record)))
    }

    fn authorize_monitoring(
        &self,
        path: &Path,
        expected: &str,
        enable: impl FnOnce() -> Result<(), String>,
    ) -> Result<(), String> {
        let guard = self.uncertain.lock().map_err(unavailable)?;
        if *guard {
            return Err(UNAVAILABLE.into());
        }
        let current = read_clean(path)?.ok_or(CONFLICT)?;
        if current.preferences_revision != expected || !current.desired.local_monitoring {
            return Err(CONFLICT.into());
        }
        enable()
    }
}

#[cfg(target_os = "android")]
mod platform {
    use super::*;
    static STORE: Store = Store::new();
    fn path() -> Result<std::path::PathBuf, String> {
        Ok(crate::android_worker_token_store::journal_root()?
            .join("worker-resource-preferences-v1.json"))
    }
    pub(crate) fn execution_snapshot() -> Result<ExecutionPreferences, String> {
        STORE.execution_snapshot(&path()?)
    }
    pub(crate) fn verify_execution(
        snapshot: &ExecutionPreferences,
        durable: bool,
    ) -> Result<(), String> {
        // Fast streaming check does not even resolve an Android path.
        if durable {
            STORE.verify_execution(&path()?, snapshot, true)
        } else {
            STORE.verify_execution(Path::new(""), snapshot, false)
        }
    }
    pub(crate) fn read() -> Result<PreferencesView, String> {
        STORE.read(&path()?)
    }
    pub(crate) fn initialize(legacy: Option<&str>) -> Result<PreferencesView, String> {
        STORE.initialize(&path()?, legacy)
    }
    pub(crate) fn save(expected: &str, document: &str) -> Result<PreferencesView, String> {
        STORE.save_with(
            &path()?,
            expected,
            document,
            |_| Ok(()),
            || crate::android_resource_snapshot::set_enabled(false),
        )
    }
    pub(crate) fn enable_monitoring(expected: &str) -> Result<(), String> {
        STORE.authorize_monitoring(&path()?, expected, || {
            // Foreground is rechecked natively by the collector on sampling.
            if !crate::android_resource_snapshot::foreground_now()? {
                return Err("Pomiary w tle niedostępne".into());
            }
            crate::android_resource_snapshot::set_enabled(true)
        })
    }
}
#[cfg(target_os = "android")]
pub(crate) use platform::{
    enable_monitoring, execution_snapshot, initialize, read, save, verify_execution,
};

#[cfg(test)]
mod tests {
    use super::*;
    use std::{path::PathBuf, sync::Barrier};
    struct Dir(PathBuf);
    impl Dir {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "arena398-{}",
                crate::android_update_coordinator::random_nonce().unwrap()
            ));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
        fn path(&self) -> PathBuf {
            self.0.join("preferences.json")
        }
    }
    impl Drop for Dir {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }
    fn init(store: &Store, path: &Path) -> LocalResourcePreferences {
        store.initialize(path, None).unwrap().record.unwrap()
    }
    fn document(desired: &DesiredPreferences) -> String {
        serde_json::to_string(desired).unwrap()
    }
    fn example() -> DesiredPreferences {
        DesiredPreferences {
            local_monitoring: true,
            limits: Limits {
                ram_reserve_bytes: Preference::Configured(0),
                disk_reserve_bytes: Preference::Configured(MAX_BYTES),
                max_execution_ram_bytes: Preference::Configured(0),
                max_context_size: Preference::Configured(2048),
                max_threads: Preference::Configured(2),
                min_battery_percent: Preference::Configured(0),
                max_thermal_status: Preference::Configured(6),
                require_charging: Preference::Configured(false),
            },
        }
    }

    #[test]
    fn first_read_is_uninitialized_no_file_or_defaults_claimed() {
        let dir = Dir::new();
        let path = dir.path();
        let view = Store::new().read(&path).unwrap();
        assert_eq!(view.state, "uninitialized");
        assert!(view.record.is_none());
        assert!(!view.background_supported);
        assert_eq!(view.enforcement, "not_verified");
        assert!(absent(&path).unwrap());
    }

    #[test]
    fn every_unset_limit_gets_its_own_default() {
        let filled = Limits::default().or_defaults();
        assert_eq!(filled.ram_reserve_bytes, Preference::Configured(0));
        assert_eq!(filled.disk_reserve_bytes, Preference::Configured(3_000_000_000));
        assert_eq!(filled.require_charging, Preference::NotConfigured);
        let partly = Limits {
            max_threads: Preference::Configured(4),
            disk_reserve_bytes: Preference::NotConfigured,
            ..Limits::default()
        }
        .or_defaults();
        assert_eq!(partly.max_threads, Preference::Configured(4));
        assert_eq!(partly.disk_reserve_bytes, Preference::Configured(3_000_000_000));
        assert_eq!(partly.ram_reserve_bytes, Preference::Configured(0));
        assert_eq!(partly.max_context_size, Preference::NotConfigured);
    }

    #[test]
    fn first_start_enables_monitoring_unless_legacy_zero_and_never_reapplies() {
        for legacy in [None, Some("0"), Some("true"), Some(" 1"), Some("1")] {
            let dir = Dir::new();
            let path = dir.path();
            let record = Store::new()
                .initialize(&path, legacy)
                .unwrap()
                .record
                .unwrap();
            assert_eq!(record.desired.local_monitoring, legacy != Some("0"));
            assert_eq!(record.desired.limits, Limits::default());
            assert!(!record.background_enabled);
            assert!(record.legacy_monitoring_migration_complete);
            let reopened = Store::new()
                .initialize(&path, Some("1"))
                .unwrap()
                .record
                .unwrap();
            assert_eq!(record, reopened);
            assert_eq!(fs::metadata(&path).unwrap().mode() & 0o777, 0o600);
            assert!(absent(&path.with_extension("next")).unwrap());
            assert!(absent(&path.with_extension("intent")).unwrap());
        }
    }

    // A record as saved by an app version whose default was "off".
    fn older_record(path: &Path, local_monitoring: bool) -> LocalResourcePreferences {
        let mut desired = example();
        desired.local_monitoring = local_monitoring;
        let record = LocalResourcePreferences::new(desired).unwrap();
        commit(path, &record, |_| Ok(())).unwrap();
        record
    }
    fn save_off(store: &Store, path: &Path, from: &LocalResourcePreferences) {
        let mut desired = from.desired.clone();
        desired.local_monitoring = false;
        store
            .save(
                path,
                &from.preferences_revision,
                &document(&desired),
                |_| Ok(()),
            )
            .unwrap();
    }
    fn reopened_monitoring(path: &Path) -> bool {
        init(&Store::new(), path).desired.local_monitoring
    }

    #[test]
    fn older_saved_off_is_enabled_once_and_keeps_limits() {
        let dir = Dir::new();
        let path = dir.path();
        let old = older_record(&path, false);
        let store = Store::new();
        let record = init(&store, &path);
        assert!(record.desired.local_monitoring);
        assert_eq!(record.desired.limits, old.desired.limits);
        assert_ne!(record.preferences_revision, old.preferences_revision);
        save_off(&store, &path, &record);
        assert!(!reopened_monitoring(&path));
    }

    #[test]
    fn older_saved_on_is_unchanged_and_later_off_is_respected() {
        let dir = Dir::new();
        let path = dir.path();
        let old = older_record(&path, true);
        let store = Store::new();
        assert_eq!(init(&store, &path), old);
        save_off(&store, &path, &old);
        assert!(!reopened_monitoring(&path));
    }

    #[test]
    fn off_chosen_after_first_start_is_respected() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let record = init(&store, &path);
        save_off(&store, &path, &record);
        assert!(!reopened_monitoring(&path));
    }

    #[test]
    fn cas_roundtrip_restart_and_stale_migration() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let initial = init(&store, &path);
        let mut desired = example();
        desired.limits.max_threads = Preference::NotConfigured;
        let new = store
            .save(
                &path,
                &initial.preferences_revision,
                &document(&desired),
                |_| Ok(()),
            )
            .unwrap()
            .record
            .unwrap();
        assert_ne!(initial.preferences_revision, new.preferences_revision);
        assert_eq!(new.desired, desired);
        let restarted = Store::new();
        assert_eq!(restarted.read(&path).unwrap().record, Some(new.clone()));
        assert_eq!(
            restarted.initialize(&path, Some("0")).unwrap().record,
            Some(new.clone())
        );
        let bytes = fs::read(&path).unwrap();
        assert_eq!(
            restarted
                .save(
                    &path,
                    &initial.preferences_revision,
                    &document(&desired),
                    |_| Ok(())
                )
                .unwrap_err(),
            CONFLICT
        );
        assert_eq!(fs::read(&path).unwrap(), bytes);
        // Missing storage cannot accept an old CAS or silently reconstruct limits.
        fs::remove_file(&path).unwrap();
        assert!(restarted
            .save(
                &path,
                &new.preferences_revision,
                &document(&desired),
                |_| Ok(())
            )
            .is_err());
        let again = init(&restarted, &path);
        assert_ne!(again.preferences_revision, new.preferences_revision);
        assert_eq!(again.desired.limits, Limits::default());
    }

    #[test]
    fn strict_ranges_and_tristates() {
        assert!(example().validate().is_ok());
        let mut d = example();
        d.limits.ram_reserve_bytes = Preference::Configured(MAX_BYTES + 1);
        assert!(d.validate().is_err());
        let mut d = example();
        d.limits.disk_reserve_bytes = Preference::Configured(MAX_BYTES + 1);
        assert!(d.validate().is_err());
        let mut d = example();
        d.limits.max_execution_ram_bytes = Preference::Configured(MAX_BYTES + 1);
        assert!(d.validate().is_err());
        for v in [0, MAX_CONTEXT_OR_THREADS + 1] {
            let mut d = example();
            d.limits.max_context_size = Preference::Configured(v);
            assert!(d.validate().is_err());
            let mut d = example();
            d.limits.max_threads = Preference::Configured(v);
            assert!(d.validate().is_err());
        }
        let mut d = example();
        d.limits.min_battery_percent = Preference::Configured(101);
        assert!(d.validate().is_err());
        let mut d = example();
        d.limits.max_thermal_status = Preference::Configured(7);
        assert!(d.validate().is_err());
        let d = DesiredPreferences::default();
        assert_eq!(DesiredPreferences::parse(&document(&d)).unwrap(), d);
        assert_eq!(
            DesiredPreferences::parse(&document(&example())).unwrap(),
            example()
        );
        for v in [
            Preference::Unknown,
            Preference::NotConfigured,
            Preference::Configured(false),
            Preference::Configured(true),
        ] {
            let mut d = example();
            d.limits.require_charging = v;
            assert_eq!(DesiredPreferences::parse(&document(&d)).unwrap(), d);
        }
    }

    #[test]
    fn panel_proposal_is_partial_and_checked_like_a_save() {
        let good = serde_json::json!({
            "disk_reserve_bytes": {"state": "configured", "value": 5_000_000_000u64},
            "require_charging": {"state": "configured", "value": true},
            "max_threads": {"state": "not_configured"},
        });
        assert_eq!(checked_proposal(&good).unwrap(), good);
        for bad in [
            serde_json::json!({}),
            serde_json::json!([]),
            serde_json::json!({"local_monitoring": true}),
            serde_json::json!({"max_threads": {"state": "unknown"}}),
            serde_json::json!({"max_threads": {"state": "configured", "value": 0}}),
            serde_json::json!({"max_threads": {"state": "configured", "value": 2, "note": 1}}),
            serde_json::json!({"max_threads": 2}),
            serde_json::json!({"min_battery_percent": {"state": "configured", "value": 101}}),
            serde_json::json!({"require_charging": {"state": "configured", "value": 1}}),
            serde_json::json!({"disk_reserve_bytes": {"state": "configured", "value": MAX_BYTES + 1}}),
        ] {
            assert!(checked_proposal(&bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn malformed_ipc_never_mutates_store() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let initial = init(&store, &path);
        let before = fs::read(&path).unwrap();
        let valid = document(&example());
        let malformed = [
            valid.replace(
                "\"local_monitoring\":true",
                "\"local_monitoring\":true,\"local_monitoring\":false",
            ),
            valid.replace("\"local_monitoring\":true,", ""),
            valid.replace("\"local_monitoring\":true", "\"local_monitoring\":1"),
            valid.replace(
                "\"max_threads\":{\"state\":\"configured\",\"value\":2}",
                "\"max_threads\":{\"state\":\"configured\",\"value\":2.0}",
            ),
            valid.replace(
                "\"max_threads\":{\"state\":\"configured\",\"value\":2}",
                "\"max_threads\":{\"state\":\"configured\",\"value\":-1}",
            ),
            valid.replace(
                "\"max_threads\":{\"state\":\"configured\",\"value\":2}",
                "\"max_threads\":{\"state\":\"configured\",\"value\":true}",
            ),
            valid.replace(
                "\"max_threads\":{\"state\":\"configured\",\"value\":2}",
                "\"max_threads\":{\"state\":\"unknown\",\"value\":2}",
            ),
            valid.replace(
                "\"max_threads\":{\"state\":\"configured\",\"value\":2}",
                "\"max_threads\":{\"state\":\"configured\",\"value\":2,\"value\":3}",
            ),
            valid.replace(
                "\"max_threads\":{\"state\":\"configured\",\"value\":2}",
                "\"max_threads\":{\"state\":\"configured\",\"value\":2,\"extra\":0}",
            ),
            format!("{} ", " ".repeat(MAX_DOCUMENT)),
            format!("{valid}null"),
            valid.replace("\"max_threads\":{\"state\":\"configured\",\"value\":2}", "\"max_threads\":{\"state\":\"unknown\",\"value\":null}"),
            valid.replace("\"max_threads\":{\"state\":\"configured\",\"value\":2}", "\"max_threads\":{\"state\":\"configured\"}"),
            valid.replace("\"max_threads\":{\"state\":\"configured\",\"value\":2}", "\"max_threads\":{\"state\":\"not_configured\",\"state\":\"configured\",\"value\":2}"),
            format!("[true,{}]",serde_json::to_string(&example().limits).unwrap()),
        ];
        for invalid in malformed {
            assert_ne!(invalid, valid);
            assert!(
                store
                    .save(&path, &initial.preferences_revision, &invalid, |_| Ok(()))
                    .is_err(),
                "{invalid}"
            );
            assert_eq!(fs::read(&path).unwrap(), before);
        }
        assert!(store.save(&path, "invalid", &valid, |_| Ok(())).is_err());
    }

    #[test]
    fn two_concurrent_writers_one_cas_wins() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let initial = init(&store, &path);
        let barrier = Barrier::new(3);
        let results = std::thread::scope(|s| {
            let run = |n: u32| {
                barrier.wait();
                let mut d = example();
                d.limits.max_threads = Preference::Configured(n);
                store.save(&path, &initial.preferences_revision, &document(&d), |_| {
                    Ok(())
                })
            };
            let a = s.spawn(move || run(2));
            let b = s.spawn(move || run(3));
            barrier.wait();
            [a.join().unwrap(), b.join().unwrap()]
        });
        assert_eq!(results.iter().filter(|v| v.is_ok()).count(), 1);
        assert_eq!(
            results
                .iter()
                .filter(|v| v.as_ref().is_err_and(|e| e == CONFLICT))
                .count(),
            1
        );
        let winner = results.into_iter().find_map(Result::ok).unwrap().record;
        assert_eq!(Store::new().read(&path).unwrap().record, winner);
    }

    #[test]
    fn injected_write_faults_never_claim_success_or_adopt_staging() {
        for point in [
            Point::IntentCreate,
            Point::IntentSync,
            Point::StageCreate,
            Point::StageWrite,
            Point::StageSync,
            Point::Rename,
            Point::DirectorySync,
            Point::Readback,
            Point::IntentRemove,
            Point::FinalSync,
        ] {
            let dir = Dir::new();
            let path = dir.path();
            let store = Store::new();
            let initial = init(&store, &path);
            assert!(store
                .save(
                    &path,
                    &initial.preferences_revision,
                    &document(&example()),
                    |p| if p == point {
                        Err("injected".into())
                    } else {
                        Ok(())
                    }
                )
                .is_err());
            assert!(store.read(&path).is_err());
            let restart = Store::new();
            match point {
                Point::IntentCreate => {
                    assert_eq!(restart.read(&path).unwrap().record, Some(initial))
                }
                // Data and directory are already durable before intent removal.
                Point::FinalSync => assert_eq!(
                    restart.read(&path).unwrap().record.unwrap().desired,
                    example()
                ),
                _ => {
                    assert!(restart.read(&path).is_err(), "{point:?}");
                    assert!(restart.initialize(&path, Some("1")).is_err());
                    assert!(restart
                        .save(
                            &path,
                            &initial.preferences_revision,
                            &document(&example()),
                            |_| Ok(())
                        )
                        .is_err());
                }
            }
        }
    }

    #[test]
    fn corrupt_unknown_version_oversize_and_symlink_are_not_reinitialized() {
        for kind in 0..7 {
            let dir = Dir::new();
            let path = dir.path();
            let store = Store::new();
            let mut record = init(&store, &path);
            match kind {
                0 => fs::write(&path, b"{").unwrap(),
                1 => {
                    record.schema_version = 2;
                    fs::write(&path, serde_json::to_vec(&record).unwrap()).unwrap();
                }
                2 => fs::write(&path, vec![b' '; MAX_DOCUMENT + 1]).unwrap(),
                3 => {
                    record.background_enabled = true;
                    fs::write(&path, serde_json::to_vec(&record).unwrap()).unwrap();
                }
                4 => {
                    fs::remove_file(&path).unwrap();
                    std::os::unix::fs::symlink(dir.0.join("absent"), &path).unwrap();
                }
                5 => {
                    use std::os::unix::fs::PermissionsExt;
                    fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
                }
                _ => {
                    fs::write(path.with_extension("next"), b"unfinished").unwrap();
                }
            }
            assert!(store.read(&path).is_err());
            assert!(store.initialize(&path, Some("1")).is_err());
            assert!(store
                .save(
                    &path,
                    &record.preferences_revision,
                    &document(&example()),
                    |_| Ok(())
                )
                .is_err());
        }
    }
    #[test]
    fn failed_first_migration_never_returns_saved_or_reapplies_ambiguous_intent() {
        for point in [
            Point::IntentCreate,
            Point::StageWrite,
            Point::Rename,
            Point::Readback,
            Point::FinalSync,
        ] {
            let dir = Dir::new();
            let path = dir.path();
            let store = Store::new();
            assert!(store
                .initialize_with(&path, Some("1"), |p| if p == point {
                    Err("injected migration failure".into())
                } else {
                    Ok(())
                })
                .is_err());
            assert!(store.read(&path).is_err());
            let reopened = Store::new();
            match point {
                Point::IntentCreate => assert!(reopened.read(&path).unwrap().record.is_none()),
                Point::FinalSync => {
                    let record = reopened.initialize(&path, None).unwrap().record.unwrap();
                    assert!(record.desired.local_monitoring);
                    assert_eq!(record.desired.limits, Limits::default());
                }
                _ => {
                    assert!(reopened.read(&path).is_err());
                    assert!(reopened.initialize(&path, None).is_err());
                }
            }
        }
    }

    #[test]
    fn simultaneous_initialization_commits_one_migration() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let barrier = Barrier::new(3);
        let results = std::thread::scope(|s| {
            let run = |legacy| {
                barrier.wait();
                store.initialize(&path, legacy).unwrap().record.unwrap()
            };
            let a = s.spawn(move || run(Some("1")));
            let b = s.spawn(move || run(None));
            barrier.wait();
            (a.join().unwrap(), b.join().unwrap())
        });
        assert_eq!(results.0, results.1);
        assert_eq!(Store::new().read(&path).unwrap().record, Some(results.0));
    }
    #[test]
    fn monitoring_requires_current_saved_opt_in_and_disarms_before_commit() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let first = init(&store, &path);
        save_off(&store, &path, &first);
        let initial = store.read(&path).unwrap().record.unwrap();
        let enabled = std::cell::Cell::new(false);
        let arm = || {
            enabled.set(true);
            Ok(())
        };
        assert!(store
            .authorize_monitoring(&path, &initial.preferences_revision, arm)
            .is_err());
        assert!(!enabled.get());
        let next = store
            .save(
                &path,
                &initial.preferences_revision,
                &document(&example()),
                |_| Ok(()),
            )
            .unwrap()
            .record
            .unwrap();
        assert!(store
            .authorize_monitoring(&path, &initial.preferences_revision, arm)
            .is_err());
        store
            .authorize_monitoring(&path, &next.preferences_revision, arm)
            .unwrap();
        assert!(enabled.get());
        let mut desired = example();
        desired.local_monitoring = false;
        assert!(store
            .save_with(
                &path,
                &next.preferences_revision,
                &document(&desired),
                |point| {
                    assert!(!enabled.get());
                    if point == Point::Rename {
                        Err("fault".into())
                    } else {
                        Ok(())
                    }
                },
                || {
                    enabled.set(false);
                    Ok(())
                }
            )
            .is_err());
        assert!(!enabled.get());
        assert!(store
            .authorize_monitoring(&path, &next.preferences_revision, arm)
            .is_err());
        assert!(!enabled.get());
    }
    #[test]
    fn concurrent_enable_and_commit_leave_new_revision_disarmed() {
        use std::sync::atomic::{AtomicBool, Ordering};
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let initial = init(&store, &path);
        let prior = store
            .save(
                &path,
                &initial.preferences_revision,
                &document(&example()),
                |_| Ok(()),
            )
            .unwrap()
            .record
            .unwrap();
        let enabled = AtomicBool::new(false);
        let barrier = Barrier::new(2);
        let revision = &prior.preferences_revision;
        let mut desired = example();
        desired.local_monitoring = false;
        let new = std::thread::scope(|threads| {
            let activate = threads.spawn(|| {
                store.authorize_monitoring(&path, revision, || {
                    enabled.store(true, Ordering::SeqCst);
                    barrier.wait();
                    Ok(())
                })
            });
            barrier.wait();
            let saved = store
                .save_with(
                    &path,
                    revision,
                    &document(&desired),
                    |_| Ok(()),
                    || {
                        enabled.store(false, Ordering::SeqCst);
                        Ok(())
                    },
                )
                .unwrap();
            activate.join().unwrap().unwrap();
            saved.record.unwrap()
        });
        assert!(!enabled.load(Ordering::SeqCst));
        assert_ne!(new.preferences_revision, *revision);
        for stale in [revision, &new.preferences_revision] {
            assert!(store
                .authorize_monitoring(&path, stale, || {
                    enabled.store(true, Ordering::SeqCst);
                    Ok(())
                })
                .is_err());
        }
        assert!(!enabled.load(Ordering::SeqCst));
    }
    #[test]
    fn execution_snapshot_is_fenced_by_save_and_uncertain_commit() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        assert!(store.execution_snapshot(&path).is_err());
        let initial = init(&store, &path);
        let old = store.execution_snapshot(&path).unwrap();
        store.verify_execution(&path, &old, true).unwrap();
        let new = store
            .save(
                &path,
                &initial.preferences_revision,
                &document(&example()),
                |_| Ok(()),
            )
            .unwrap()
            .record
            .unwrap();
        assert!(store.verify_execution(&path, &old, false).is_err());
        let current = store.execution_snapshot(&path).unwrap();
        store.verify_execution(&path, &current, true).unwrap();
        assert!(store
            .save(
                &path,
                &new.preferences_revision,
                &document(&example()),
                |p| if p == Point::Rename {
                    Err("injected".into())
                } else {
                    Ok(())
                }
            )
            .is_err());
        assert!(store.verify_execution(&path, &current, false).is_err());
        assert!(store.execution_snapshot(&path).is_err());
    }
    #[test]
    fn execution_boundary_never_waits_for_concurrent_preference_writer() {
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let initial = init(&store, &path);
        let snapshot = store.execution_snapshot(&path).unwrap();
        let entered = Barrier::new(2);
        let release = Barrier::new(2);
        std::thread::scope(|s| {
            let writer = s.spawn(|| {
                store.save(
                    &path,
                    &initial.preferences_revision,
                    &document(&example()),
                    |p| {
                        if p == Point::StageWrite {
                            entered.wait();
                            release.wait();
                        }
                        Ok(())
                    },
                )
            });
            entered.wait();
            let refused = store.verify_execution(&path, &snapshot, false).is_err();
            let read_refused = store.execution_snapshot(&path).is_err();
            release.wait();
            writer.join().unwrap().unwrap();
            assert!(refused && read_refused);
        });
        assert!(store.verify_execution(&path, &snapshot, true).is_err());
    }
    #[test]
    fn c2_durable_revision_and_busy_or_failed_writer_fence_historical_checks() {
        use crate::android_resource_gate::{synthetic_preparation, RevisionView};
        let dir = Dir::new();
        let path = dir.path();
        let store = Store::new();
        let initial = init(&store, &path);
        let next = store
            .save(
                &path,
                &initial.preferences_revision,
                &document(&example()),
                |_| Ok(()),
            )
            .unwrap()
            .record
            .unwrap();
        let checked = store.execution_snapshot(&path).unwrap();
        let id = crate::android_runtime_observation::SessionIdentity {
            session_id: "1".repeat(32),
            model_id: 1,
            version_id: 2,
            decision_id: 3,
            sha256: "a".repeat(64),
            size_bytes: 4096,
        };
        let proof = synthetic_preparation(&checked, id).unwrap();
        let project = |desired: Option<&ExecutionPreferences>| {
            serde_json::to_value(RevisionView::project(
                Some(proof.clone()),
                || true,
                desired,
                |p| store.verify_execution(&path, p, false).is_ok(),
            ))
            .unwrap()
        };
        assert_eq!(
            project(Some(&checked))["checked_revision"],
            checked.revision()
        );
        let entered = Barrier::new(2);
        let release = Barrier::new(2);
        std::thread::scope(|s| {
            let writer = s.spawn(|| {
                store.save(
                    &path,
                    &next.preferences_revision,
                    &document(&example()),
                    |point| {
                        if point == Point::StageWrite {
                            entered.wait();
                            release.wait();
                        }
                        Ok(())
                    },
                )
            });
            entered.wait();
            let busy = project(Some(&checked));
            let refused = store.execution_snapshot(&path).is_err();
            release.wait();
            writer.join().unwrap().unwrap();
            assert!(
                refused && busy["desired_revision"].is_null() && busy["checked_revision"].is_null()
            );
        });
        let current = store.execution_snapshot(&path).unwrap();
        let v = project(Some(&current));
        assert_eq!(v["desired_revision"], current.revision());
        assert!(v["checked_revision"].is_null());
        assert_eq!(
            v["last_preparation_check"]["checked_revision"],
            checked.revision()
        );
        assert!(store
            .save(&path, current.revision(), &document(&example()), |point| {
                if point == Point::Rename {
                    Err("synthetic commit failure".into())
                } else {
                    Ok(())
                }
            })
            .is_err());
        assert!(store.execution_snapshot(&path).is_err());
        let failed = project(Some(&current));
        assert!(
            failed["desired_revision"].is_null()
                && failed["checked_revision"].is_null()
                && failed["applied_revision"].is_null()
        );
    }
}
