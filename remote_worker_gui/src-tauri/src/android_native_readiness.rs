//! #829: which GGUF from the app-private cache the phone advertises to Arena
//! as ready for native (protocol 4) jobs.
//!
//! The record is written only after a completed, SHA-256 verified
//! preparation. Advertising compares a cheap filesystem stamp, so it is a
//! routing hint, not byte verification: `load_verified_embedded_model`
//! re-verifies the full SHA-256 before every native load.
use crate::android_model_cache::valid_digest;
use serde::{Deserialize, Serialize};
use std::fs::{self, File, Metadata};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

/// Protocol announced for jobs executed by the embedded native llama.cpp.
#[cfg(target_os = "android")]
pub(crate) const NATIVE_PROTOCOL_VERSION: u8 = 4;
const RECORD_NAME: &str = "worker-native-ready.json";
const MAX_RECORD_BYTES: u64 = 1024;
const SCHEMA_VERSION: u32 = 1;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    schema_version: u32,
    sha256: String,
    size_bytes: u64,
    stamp: Stamp,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Stamp {
    dev: u64,
    ino: u64,
    mtime_s: i64,
    mtime_ns: i64,
}

#[cfg(unix)]
fn stamp(meta: &Metadata) -> Stamp {
    use std::os::unix::fs::MetadataExt;
    Stamp { dev: meta.dev(), ino: meta.ino(), mtime_s: meta.mtime(), mtime_ns: meta.mtime_nsec() }
}

#[cfg(not(unix))]
fn stamp(_meta: &Metadata) -> Stamp {
    Stamp { dev: 0, ino: 0, mtime_s: 0, mtime_ns: 0 }
}

fn record_path(root: &Path) -> Result<PathBuf, String> {
    // Sibling of the content-addressed cache, so cache inventory/GC never
    // sees it as a model entry.
    Ok(root.parent().ok_or("Nieprawidłowy katalog cache GGUF")?.join(RECORD_NAME))
}

fn model_meta(root: &Path, digest: &str) -> Option<Metadata> {
    let (file, _) = crate::android_model_cache::open_cached(root, digest).ok()??;
    let meta = file.metadata().ok()?;
    meta.is_file().then_some(meta)
}

/// Remember the model just prepared and verified (exact size and SHA-256).
pub(crate) fn record_prepared(root: &Path, digest: &str, size_bytes: u64) -> Result<(), String> {
    if !valid_digest(digest) {
        return Err("Nieprawidłowy SHA-256 modelu".into());
    }
    let meta = model_meta(root, digest).ok_or("Brak zweryfikowanego pliku GGUF w cache")?;
    if meta.len() != size_bytes {
        return Err("Rozmiar GGUF w cache różni się od zweryfikowanego".into());
    }
    let record = Record {
        schema_version: SCHEMA_VERSION,
        sha256: digest.to_owned(),
        size_bytes,
        stamp: stamp(&meta),
    };
    let target = record_path(root)?;
    let temp = target.with_extension("json.tmp");
    let bytes = serde_json::to_vec(&record).map_err(|_| "Nie można zapisać gotowości modelu")?;
    {
        let mut file = File::create(&temp).map_err(|_| "Nie można zapisać gotowości modelu")?;
        file.write_all(&bytes).and_then(|_| file.sync_all())
            .map_err(|_| "Nie można zapisać gotowości modelu")?;
    }
    fs::rename(&temp, &target).map_err(|_| "Nie można zapisać gotowości modelu")?;
    Ok(())
}

/// Forget the advertised model (e.g. after it was retired from the cache).
#[allow(dead_code)]
pub(crate) fn clear(root: &Path) -> Result<(), String> {
    match fs::remove_file(record_path(root)?) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(_) => Err("Nie można usunąć gotowości modelu".into()),
    }
}

/// The digest to advertise, only if the recorded file is still the same
/// inode, size and modification time. Anything else: nothing to advertise.
pub(crate) fn current(root: &Path) -> Option<String> {
    let path = record_path(root).ok()?;
    let file = File::open(path).ok()?;
    let mut text = String::new();
    file.take(MAX_RECORD_BYTES + 1).read_to_string(&mut text).ok()?;
    if text.len() as u64 > MAX_RECORD_BYTES {
        return None;
    }
    let record: Record = serde_json::from_str(&text).ok()?;
    if record.schema_version != SCHEMA_VERSION || !valid_digest(&record.sha256) {
        return None;
    }
    let meta = model_meta(root, &record.sha256)?;
    (meta.len() == record.size_bytes && stamp(&meta) == record.stamp).then_some(record.sha256)
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TempDir(PathBuf);
    impl TempDir {
        fn path(&self) -> &Path { &self.0 }
    }
    impl Drop for TempDir {
        fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
    }
    fn setup() -> (TempDir, PathBuf, String) {
        use std::sync::atomic::{AtomicU64, Ordering};
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let dir = TempDir(std::env::temp_dir().join(format!(
            "arena-native-ready-{}-{}", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed))));
        fs::create_dir_all(dir.path()).unwrap();
        let root = dir.path().join("worker-gguf-models");
        fs::create_dir(&root).unwrap();
        let digest = "a".repeat(64);
        fs::write(root.join(format!("{digest}.gguf")), b"GGUFdata").unwrap();
        (dir, root, digest)
    }

    #[test]
    fn nothing_advertised_without_record() {
        let (_dir, root, _) = setup();
        assert_eq!(current(&root), None);
    }

    #[test]
    fn recorded_model_is_advertised_until_file_changes() {
        let (_dir, root, digest) = setup();
        record_prepared(&root, &digest, 8).unwrap();
        assert_eq!(current(&root).as_deref(), Some(digest.as_str()));
        // Replaced file (new inode) is no longer advertised.
        let path = root.join(format!("{digest}.gguf"));
        fs::remove_file(&path).unwrap();
        assert_eq!(current(&root), None);
        fs::write(&path, b"GGUFdata").unwrap();
        assert_eq!(current(&root), None);
    }

    #[test]
    fn wrong_size_bad_digest_and_corrupt_record_are_refused() {
        let (_dir, root, digest) = setup();
        assert!(record_prepared(&root, &digest, 9).is_err());
        assert!(record_prepared(&root, "bad", 8).is_err());
        assert!(record_prepared(&root, &"b".repeat(64), 8).is_err());
        fs::write(record_path(&root).unwrap(), b"{not json").unwrap();
        assert_eq!(current(&root), None);
        fs::write(record_path(&root).unwrap(), vec![b' '; 2048]).unwrap();
        assert_eq!(current(&root), None);
    }

    #[test]
    fn clear_removes_advertisement() {
        let (_dir, root, digest) = setup();
        record_prepared(&root, &digest, 8).unwrap();
        clear(&root).unwrap();
        clear(&root).unwrap();
        assert_eq!(current(&root), None);
    }
}
