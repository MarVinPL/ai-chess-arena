//! One ephemeral local cache observation. Never admission, readiness,
//! cleanup authority, or proof of residency. No persistent store or polling.
use crate::android_model_cache::{model_path, verify_model};
use crate::android_model_source::ApprovedGguf;
use crate::android_update_coordinator::{random_nonce, system_unix_ms};
use serde::Serialize;
use std::fs::{self, File, Metadata};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

const VALID_MS: u64 = 15_000;
const MAX_PATH_BYTES: usize = 4096;
const MAX_GENERATION: u64 = (1u64 << 53) - 1;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub(crate) struct CacheObservation {
    schema_version: u32,
    state: &'static str,
    scope: &'static str,
    verification_method: &'static str,
    verification_id: String,
    process_session_id: String,
    cache_generation: u64,
    model_id: u64,
    version_id: u64,
    decision_id: u64,
    sha256: String,
    size_bytes: u64,
    verified_at_ms: u64,
    valid_until_ms: u64,
}

impl CacheObservation {
    // Diagnostic serialization only; never join this proof to a runtime
    // owner or infer a fresh authorization from the same digest.
    pub(crate) fn valid_at_wall(&self, now: u64) -> bool {
        self.verified_at_ms <= now
            && now < self.valid_until_ms
            && self.valid_until_ms.checked_sub(self.verified_at_ms) == Some(VALID_MS)
    }
    pub(crate) fn matches(&self, approved: &ApprovedGguf) -> bool {
        self.model_id == approved.model_id
            && self.version_id == approved.version_id
            && self.decision_id == approved.decision_id
            && self.sha256 == approved.sha256
            && self.size_bytes == approved.size_bytes
    }
}

// Local-only filesystem identity. Never serialize or expose paths/inodes.
#[derive(Clone, Debug, PartialEq, Eq)]
struct Stamp {
    dev: u64,
    ino: u64,
    len: u64,
    mode: u32,
    uid: u32,
    gid: u32,
    links: u64,
    mtime: (i64, i64),
    ctime: (i64, i64),
}
impl Stamp {
    #[cfg(unix)]
    fn capture(m: &Metadata) -> Option<Self> {
        use std::os::unix::fs::MetadataExt;
        Some(Self {
            dev: m.dev(),
            ino: m.ino(),
            len: m.len(),
            mode: m.mode(),
            uid: m.uid(),
            gid: m.gid(),
            links: m.nlink(),
            mtime: (m.mtime(), m.mtime_nsec()),
            ctime: (m.ctime(), m.ctime_nsec()),
        })
    }
    #[cfg(not(unix))]
    fn capture(_: &Metadata) -> Option<Self> {
        None
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct Binding {
    root: PathBuf,
    target: PathBuf,
    directory: Stamp,
    file: Stamp,
}
impl Binding {
    fn capture(root: &Path, digest: &str, size: u64) -> Option<Self> {
        // Only native canonical cache callers supply the root; bound retained
        // path storage and reject symlink directory/file and hard-linked files.
        if !root.is_absolute() || root.as_os_str().len() > MAX_PATH_BYTES {
            return None;
        }
        let target = model_path(root, digest).ok()?;
        let directory = fs::symlink_metadata(root).ok()?;
        let meta = fs::symlink_metadata(&target).ok()?;
        if !matches!(fs::symlink_metadata(root.join(format!("{digest}.gguf.partial"))),
            Err(e) if e.kind()==std::io::ErrorKind::NotFound)
        {
            return None;
        }
        if !directory.file_type().is_dir() || !meta.file_type().is_file() || meta.len() != size {
            return None;
        }
        let directory = Stamp::capture(&directory)?;
        let file = Stamp::capture(&meta)?;
        if file.links != 1 || Stamp::capture(&fs::symlink_metadata(root).ok()?)? != directory {
            return None;
        }
        Some(Self {
            root: root.to_owned(),
            target,
            directory,
            file,
        })
    }
    fn matches_fd(&self, file: &File) -> bool {
        file.metadata()
            .ok()
            .and_then(|m| Stamp::capture(&m))
            .as_ref()
            == Some(&self.file)
    }
    fn current(&self, digest: &str, size: u64) -> bool {
        Self::capture(&self.root, digest, size).as_ref() == Some(self)
    }
}

// Linux/Android only. One nonblocking inotify FD, two watches, no
// background thread/polling. Metadata alone can miss same-tick overwrites.
// Any event (including queue overflow or watch removal) or read error
// invalidates the slot. Watches cover the exact verified inode and root.
#[cfg(any(target_os = "linux", target_os = "android"))]
struct Watch(std::os::fd::OwnedFd);

#[cfg(any(target_os = "linux", target_os = "android"))]
impl Watch {
    fn start(binding: &Binding, file: &File) -> Option<Self> {
        use std::ffi::CString;
        use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
        use std::os::unix::ffi::OsStrExt;
        // SAFETY: inotify_init1 returns a fresh FD or -1. Own it exactly once.
        let fd = unsafe { libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC) };
        if fd < 0 {
            return None;
        }
        let watch = Self(unsafe { OwnedFd::from_raw_fd(fd) });
        let root = CString::new(binding.root.as_os_str().as_bytes()).ok()?;
        // Follow only our own open file descriptor symlink, not an
        // attacker-selected cache path. Watch the actual hashed inode.
        let inode = CString::new(format!("/proc/self/fd/{}", file.as_raw_fd())).ok()?;
        // Each mark removes itself on the first event; an unread expired
        // slot cannot accumulate an unbounded stream of changes.
        let changes = libc::IN_ONESHOT
            | libc::IN_MODIFY
            | libc::IN_ATTRIB
            | libc::IN_CLOSE_WRITE
            | libc::IN_MOVE_SELF
            | libc::IN_DELETE_SELF
            | libc::IN_UNMOUNT;
        // SAFETY: owned FD and valid NUL-terminated strings for these calls.
        let dir = unsafe {
            libc::inotify_add_watch(
                watch.0.as_raw_fd(),
                root.as_ptr(),
                changes
                    | libc::IN_CREATE
                    | libc::IN_DELETE
                    | libc::IN_MOVED_FROM
                    | libc::IN_MOVED_TO
                    | libc::IN_ONLYDIR
                    | libc::IN_DONT_FOLLOW,
            )
        };
        if dir < 0 {
            return None;
        }
        let target =
            unsafe { libc::inotify_add_watch(watch.0.as_raw_fd(), inode.as_ptr(), changes) };
        if target < 0 || target == dir {
            return None;
        }
        Some(watch)
    }

    fn quiet(&self) -> bool {
        use std::os::fd::AsRawFd;
        // One nonblocking read, no event parsing, no loop or rearming.
        // Caller discards the watch on *any* result except EAGAIN.
        let mut bytes = [0u8; 4096];
        // SAFETY: valid owned nonblocking FD, initialized writable buffer.
        let n = unsafe { libc::read(self.0.as_raw_fd(), bytes.as_mut_ptr().cast(), bytes.len()) };
        n == -1 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EAGAIN)
    }
}
#[cfg(not(any(target_os = "linux", target_os = "android")))]
struct Watch;
#[cfg(not(any(target_os = "linux", target_os = "android")))]
impl Watch {
    fn start(_: &Binding, _: &File) -> Option<Self> {
        None
    }
    fn quiet(&self) -> bool {
        false
    }
}

#[derive(Clone)]
struct Stored {
    observation: CacheObservation,
    binding: Binding,
    tick: Instant,
}
impl Stored {
    fn fresh(&self, wall: u64, tick: Instant) -> bool {
        wall >= self.observation.verified_at_ms
            && wall < self.observation.valid_until_ms
            && tick
                .checked_duration_since(self.tick)
                .is_some_and(|age| age < Duration::from_millis(VALID_MS))
    }
}
struct Slot {
    evidence: Stored,
    watch: Watch,
}
struct State {
    generation: u64,
    mutations: u64,
    disabled: bool,
    latest: Option<Slot>,
}
impl State {
    fn invalidate(&mut self) {
        self.latest = None;
        match self
            .generation
            .checked_add(1)
            .filter(|n| *n <= MAX_GENERATION)
        {
            Some(n) => self.generation = n,
            None => self.disabled = true,
        }
    }
}
struct Registry {
    state: Mutex<State>,
    session: OnceLock<Option<String>>,
}
impl Registry {
    const fn new() -> Self {
        Self {
            state: Mutex::new(State {
                generation: 0,
                mutations: 0,
                disabled: false,
                latest: None,
            }),
            session: OnceLock::new(),
        }
    }
    fn begin(&self) -> Mutation<'_> {
        // Only small state transitions and nonblocking watch checks under
        // this mutex, never hashing, stat, network, await or engine ownership.
        // Poison => no proof.
        let mut counted = false;
        let mut window_id = None;
        if let Ok(mut state) = self.state.lock() {
            state.invalidate();
            if let Some(n) = state.mutations.checked_add(1) {
                state.mutations = n;
                counted = true;
                if !state.disabled {
                    window_id = Some(state.generation);
                }
            } else {
                state.disabled = true;
            }
        }
        Mutation {
            registry: self,
            counted,
            window_id,
        }
    }
    fn invalidate(&self) {
        if let Ok(mut state) = self.state.lock() {
            state.invalidate();
        }
    }
    fn preparation_generation(&self, window: &Mutation<'_>) -> Option<u64> {
        if !std::ptr::eq(window.registry, self) || !window.counted || window.window_id.is_none() {
            return None;
        }
        let mut s = self.state.lock().ok()?;
        // Fence even another verification in the same exclusive window.
        // A joined preparation has no overlapping local writer; nested
        // HTTPS/QUIC transfer has already returned. Never keep this lock
        // across the actual hash or readback.
        s.invalidate();
        (!s.disabled && s.mutations == 1).then_some(s.generation)
    }
    fn verify_readback<'a>(
        &'a self,
        window: &Mutation<'_>,
        root: &Path,
        approved: &ApprovedGguf,
        file: &mut File,
        before: &Metadata,
    ) -> Result<Option<Candidate<'a>>, String> {
        let generation = self.preparation_generation(window);
        let binding = Binding::capture(root, &approved.sha256, approved.size_bytes)
            .filter(|b| Stamp::capture(before).as_ref() == Some(&b.file) && b.matches_fd(file))
            .and_then(|b| {
                let watch = Watch::start(&b, file)?;
                (b.matches_fd(file)
                    && b.current(&approved.sha256, approved.size_bytes)
                    && watch.quiet())
                .then_some((b, watch))
            });
        // Reuse the pre-existing single full hash/length/magic verification.
        // No candidate can be constructed by a caller from a boolean assertion.
        match verify_model(file, approved.size_bytes, &approved.sha256) {
            Ok(true) => {}
            Ok(false) => {
                self.invalidate();
                return Err("GGUF integrity failed".into());
            }
            Err(_) => {
                self.invalidate();
                return Err("GGUF verification failed".into());
            }
        }
        // Capture at hash completion, not after parsing or remote reauth.
        let tick = Instant::now();
        let wall = system_unix_ms().ok();
        let Some((generation, (binding, watch), wall)) = generation
            .zip(binding)
            .zip(wall)
            .map(|((g, b), w)| (g, b, w))
        else {
            return Ok(None);
        };
        if !binding.matches_fd(file)
            || !binding.current(&approved.sha256, approved.size_bytes)
            || !watch.quiet()
        {
            self.invalidate();
            return Ok(None);
        }
        let Some(session) = self.session.get_or_init(|| random_nonce().ok()).as_ref() else {
            return Ok(None);
        };
        let Ok(id) = random_nonce() else {
            return Ok(None);
        };
        let Some(until) = wall.checked_add(VALID_MS) else {
            return Ok(None);
        };
        let Ok(file) = file.try_clone() else {
            return Ok(None);
        };
        if approved.model_id == 0 || approved.version_id == 0 || approved.decision_id == 0 {
            return Ok(None);
        }
        let observation = CacheObservation {
            schema_version: 1,
            state: "verified_local",
            scope: "app_process_cache_observation",
            verification_method: "sha256_size_gguf_magic",
            verification_id: id,
            process_session_id: session.clone(),
            cache_generation: generation,
            model_id: approved.model_id,
            version_id: approved.version_id,
            decision_id: approved.decision_id,
            sha256: approved.sha256.clone(),
            size_bytes: approved.size_bytes,
            verified_at_ms: wall,
            valid_until_ms: until,
        };
        Ok(Some(Candidate {
            registry: self,
            window_id: window.window_id,
            stored: Stored {
                observation,
                binding,
                tick,
            },
            file,
            watch,
        }))
    }
    fn discard_if_same(&self, old: &Stored) {
        if let Ok(mut s) = self.state.lock() {
            if s.latest
                .as_ref()
                .is_some_and(|v| v.evidence.observation == old.observation)
            {
                s.invalidate();
            }
        }
    }
    fn read_at(&self, root: &Path, wall: u64, tick: Instant) -> Option<CacheObservation> {
        let old = {
            let mut s = self.state.try_lock().ok()?;
            if s.disabled || s.mutations != 0 {
                return None;
            }
            let slot = s.latest.as_ref()?;
            if !slot.watch.quiet() {
                s.invalidate();
                return None;
            }
            slot.evidence.clone()
        };
        if old.binding.root != root
            || !old.fresh(wall, tick)
            || !old
                .binding
                .current(&old.observation.sha256, old.observation.size_bytes)
        {
            self.discard_if_same(&old);
            return None;
        }
        // No lock over stat. Recheck identity/generation after concurrent
        // maintenance/verification, and freshness at the read boundary.
        self.confirm_read(old)
    }
    fn confirm_read(&self, old: Stored) -> Option<CacheObservation> {
        let Ok(now) = system_unix_ms() else {
            self.discard_if_same(&old);
            return None;
        };
        if !old.fresh(now, Instant::now()) {
            self.discard_if_same(&old);
            return None;
        }
        let mut s = self.state.try_lock().ok()?;
        if s.disabled
            || s.mutations != 0
            || s.generation != old.observation.cache_generation
            || s.latest.as_ref()?.evidence.observation != old.observation
        {
            return None;
        }
        // Check events again after stat; only the slot owns the FD, so
        // concurrent readers cannot consume an event and resurrect a proof.
        if !s.latest.as_ref()?.watch.quiet() {
            s.invalidate();
            return None;
        }
        Some(old.observation)
    }
}
pub(crate) struct Mutation<'a> {
    registry: &'a Registry,
    counted: bool,
    window_id: Option<u64>,
}
impl Drop for Mutation<'_> {
    fn drop(&mut self) {
        if self.counted {
            if let Ok(mut s) = self.registry.state.lock() {
                if let Some(n) = s.mutations.checked_sub(1) {
                    s.mutations = n;
                } else {
                    s.disabled = true;
                    s.latest = None;
                }
            }
        }
    }
}
pub(crate) struct Candidate<'a> {
    registry: &'a Registry,
    window_id: Option<u64>,
    stored: Stored,
    // Duplicate of the *same* verified descriptor, kept through parser and
    // final lease check. Not retained by the diagnostic observation.
    file: File,
    watch: Watch,
}
impl Candidate<'_> {
    // Caller holds the joined exclusive operation window and has completed
    // final reauthorization, resource check, and readback. Optional diagnostic
    // failures do not change cleanup or resource-hold authority.
    pub(crate) fn publish(self, window: &Mutation<'_>) {
        if !std::ptr::eq(window.registry, self.registry)
            || !window.counted
            || self.window_id.is_none()
            || self.window_id != window.window_id
        {
            return;
        }
        let s = &self.stored;
        let now = system_unix_ms().ok();
        if !now.is_some_and(|w| s.fresh(w, Instant::now()))
            || !s.binding.matches_fd(&self.file)
            || !s
                .binding
                .current(&s.observation.sha256, s.observation.size_bytes)
        {
            return;
        }
        if let Ok(mut state) = self.registry.state.try_lock() {
            if !state.disabled
                && state.mutations == 1
                && state.generation == s.observation.cache_generation
                && system_unix_ms()
                    .ok()
                    .is_some_and(|w| s.fresh(w, Instant::now()))
                && self.watch.quiet()
            {
                state.latest = Some(Slot {
                    evidence: self.stored,
                    watch: self.watch,
                });
            }
        }
    }
}

static CACHE: Registry = Registry::new();
pub(crate) fn begin_mutation() -> Mutation<'static> {
    CACHE.begin()
}
pub(crate) fn invalidate() {
    CACHE.invalidate();
}
pub(crate) fn verify_joined_readback(
    window: &Mutation<'_>,
    root: &Path,
    approved: &ApprovedGguf,
    file: &mut File,
    before: &Metadata,
) -> Result<Option<Candidate<'static>>, String> {
    CACHE.verify_readback(window, root, approved, file, before)
}
// Local diagnostic reader; no transport/fit consumer.
pub(crate) fn latest(root: &Path) -> Option<CacheObservation> {
    let Some(wall) = system_unix_ms().ok() else {
        CACHE.invalidate();
        return None;
    };
    CACHE.read_at(root, wall, Instant::now())
}

#[cfg(all(test, any(target_os = "linux", target_os = "android")))]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};
    use std::io::{Seek, SeekFrom};
    use std::sync::Barrier;

    struct Fixture {
        root: PathBuf,
        model: ApprovedGguf,
        bytes: Vec<u8>,
    }
    impl Fixture {
        fn new() -> Self {
            let root = std::env::temp_dir().join(format!(
                "arena-cache-observation-{}",
                random_nonce().unwrap()
            ));
            fs::create_dir(&root).unwrap();
            let bytes = b"GGUFsynthetic-cache-observation".to_vec();
            let model = ApprovedGguf {
                model_id: 1,
                version_id: 2,
                decision_id: 3,
                sha256: crate::hexfmt::hex(Sha256::digest(&bytes)),
                size_bytes: bytes.len() as u64,
                source_url: "not-used".into(),
            };
            fs::write(model_path(&root, &model.sha256).unwrap(), &bytes).unwrap();
            Self { root, model, bytes }
        }
        fn path(&self) -> PathBuf {
            model_path(&self.root, &self.model.sha256).unwrap()
        }
        fn verify<'a>(
            &self,
            registry: &'a Registry,
            window: &Mutation<'_>,
        ) -> Result<Option<Candidate<'a>>, String> {
            let mut file = File::open(self.path()).unwrap();
            let before = file.metadata().unwrap();
            registry.verify_readback(window, &self.root, &self.model, &mut file, &before)
        }
        fn read(&self, registry: &Registry) -> Option<CacheObservation> {
            registry.read_at(&self.root, system_unix_ms().unwrap(), Instant::now())
        }
        fn publish(&self, registry: &Registry) -> CacheObservation {
            let window = registry.begin();
            let candidate = self.verify(registry, &window).unwrap().unwrap();
            candidate.publish(&window);
            assert!(self.read(registry).is_none());
            drop(window);
            self.read(registry).unwrap()
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            // Exact test-owned directory only, no production cleanup authority.
            fs::remove_dir_all(&self.root).unwrap();
        }
    }

    #[test]
    fn c1_verified_readback_is_local_bounded_and_preserves_original_time() {
        let f = Fixture::new();
        let r = Registry::new();
        assert!(f.read(&r).is_none());
        let w = r.begin();
        // Nested transfer invalidates generation; joined return retains outer permit.
        {
            let _transfer = r.begin();
            assert!(f.verify(&r, &w).unwrap().is_none());
        }
        let candidate = f.verify(&r, &w).unwrap().unwrap();
        let original = candidate.stored.observation.clone();
        assert_eq!(original.valid_until_ms - original.verified_at_ms, VALID_MS);
        assert!(original.matches(&f.model));
        let mut wrong = f.model.clone();
        wrong.decision_id += 1;
        assert!(!original.matches(&wrong));
        candidate.publish(&w);
        assert!(f.read(&r).is_none());
        drop(w);
        assert_eq!(f.read(&r), Some(original.clone()));
        assert_eq!(f.read(&r), Some(original.clone()));
        let json = serde_json::to_value(&original).unwrap();
        assert_eq!(json["schema_version"], 1);
        assert_eq!(json["state"], "verified_local");
        assert_eq!(json["verification_method"], "sha256_size_gguf_magic");
        assert_eq!(original.verification_id.len(), 32);
        assert_eq!(original.process_session_id.len(), 32);
        for key in [
            "path",
            "target",
            "inode",
            "dev",
            "source_url",
            "token",
            "reservation_id",
            "ready",
            "additional_peak_bytes",
        ] {
            assert!(json.get(key).is_none(), "{key}");
        }
        assert!(!json.to_string().contains(f.root.to_str().unwrap()));
        let next = f.publish(&r);
        assert_eq!(next.process_session_id, original.process_session_id);
        assert_ne!(next.verification_id, original.verification_id);
        assert!(next.cache_generation > original.cache_generation);
    }

    #[test]
    fn c1_failed_hash_magic_and_size_never_mint_evidence() {
        let mut f = Fixture::new();
        let r = Registry::new();
        f.publish(&r);
        let mut bad = f.bytes.clone();
        bad[4] ^= 1;
        fs::write(f.path(), bad).unwrap();
        let w = r.begin();
        assert!(f.verify(&r, &w).is_err());
        drop(w);
        assert!(f.read(&r).is_none());
        fs::write(f.path(), &f.bytes).unwrap();
        f.model.size_bytes += 1;
        let w = r.begin();
        assert!(f.verify(&r, &w).is_err());
        drop(w);
        // Correct digest/size but incorrect magic.
        let old = f.path();
        let bad = b"FAILnot-a-gguf";
        f.model.sha256 = crate::hexfmt::hex(Sha256::digest(bad));
        f.model.size_bytes = bad.len() as u64;
        fs::remove_file(old).unwrap();
        fs::write(f.path(), bad).unwrap();
        let w = r.begin();
        assert!(f.verify(&r, &w).is_err());
        drop(w);
        assert!(f.read(&r).is_none());
    }

    #[test]
    fn c1_unpublished_or_wrong_window_candidate_cannot_be_reused() {
        let f = Fixture::new();
        let r = Registry::new();
        let other = Registry::new();
        let w = r.begin();
        let candidate = f.verify(&r, &w).unwrap().unwrap();
        let wrong = other.begin();
        candidate.publish(&wrong);
        drop(wrong);
        drop(w);
        assert!(f.read(&r).is_none());
        // A dropped candidate models failure/cancellation/final lease denial.
        let w = r.begin();
        drop(f.verify(&r, &w).unwrap().unwrap());
        drop(w);
        assert!(f.read(&r).is_none());
        let w = r.begin();
        let candidate = f.verify(&r, &w).unwrap().unwrap();
        drop(w);
        let new = r.begin();
        candidate.publish(&new);
        drop(new);
        assert!(f.read(&r).is_none());
    }

    #[test]
    fn c1_expiry_future_clock_and_restart_are_fail_closed() {
        let f = Fixture::new();
        let r = Registry::new();
        let first = f.publish(&r);
        let tick = r
            .state
            .lock()
            .unwrap()
            .latest
            .as_ref()
            .unwrap()
            .evidence
            .tick;
        assert!(r.read_at(&f.root, first.valid_until_ms, tick).is_none());
        assert!(f.read(&r).is_none());
        let next = f.publish(&r);
        let tick = r
            .state
            .lock()
            .unwrap()
            .latest
            .as_ref()
            .unwrap()
            .evidence
            .tick;
        assert!(r.read_at(&f.root, next.verified_at_ms - 1, tick).is_none());
        assert!(f.read(&r).is_none());
        let last = f.publish(&r);
        let tick = r
            .state
            .lock()
            .unwrap()
            .latest
            .as_ref()
            .unwrap()
            .evidence
            .tick;
        assert!(r
            .read_at(
                &f.root,
                last.verified_at_ms,
                tick + Duration::from_millis(VALID_MS)
            )
            .is_none());
        assert!(f.read(&r).is_none());
        let new_process = Registry::new();
        assert!(f.read(&new_process).is_none());
        let restarted = f.publish(&new_process);
        assert_ne!(last.process_session_id, restarted.process_session_id);
    }

    #[test]
    fn c1_same_bytes_replacement_in_place_mutation_and_links_invalidate() {
        use std::os::unix::fs::symlink;
        let f = Fixture::new();
        let r = Registry::new();
        f.publish(&r);
        let replacement = f.root.join("replacement");
        fs::write(&replacement, &f.bytes).unwrap();
        fs::rename(&replacement, f.path()).unwrap();
        assert!(f.read(&r).is_none());
        f.publish(&r);
        let mut changed = f.bytes.clone();
        changed[4] ^= 1;
        fs::write(f.path(), &changed).unwrap();
        assert!(f.read(&r).is_none());
        fs::write(f.path(), &f.bytes).unwrap();
        f.publish(&r);
        let extra = f.root.join("extra");
        fs::hard_link(f.path(), &extra).unwrap();
        assert!(f.read(&r).is_none());
        let w = r.begin();
        assert!(f.verify(&r, &w).unwrap().is_none());
        drop(w);
        fs::remove_file(&extra).unwrap();
        f.publish(&r);
        fs::rename(f.path(), &extra).unwrap();
        symlink(&extra, f.path()).unwrap();
        assert!(f.read(&r).is_none());
        let w = r.begin();
        assert!(f.verify(&r, &w).unwrap().is_none());
        drop(w);
        fs::remove_file(f.path()).unwrap();
        fs::remove_file(extra).unwrap();
        assert!(f.read(&r).is_none());
    }

    #[test]
    fn c1_mutation_during_verification_publication_and_concurrent_reader() {
        let f = Fixture::new();
        let r = Registry::new();
        f.publish(&r);
        let w = r.begin();
        let candidate = f.verify(&r, &w).unwrap().unwrap();
        // The same FD was verified, but a different target is visible now.
        let other = f.root.join("new");
        fs::write(&other, &f.bytes).unwrap();
        fs::rename(other, f.path()).unwrap();
        candidate.publish(&w);
        drop(w);
        assert!(f.read(&r).is_none());

        let w = r.begin();
        let candidate = f.verify(&r, &w).unwrap().unwrap();
        let entered = Barrier::new(2);
        let release = Barrier::new(2);
        std::thread::scope(|s| {
            s.spawn(|| {
                let _mutation = r.begin();
                entered.wait();
                release.wait();
            });
            entered.wait();
            let refused = f.read(&r).is_none();
            candidate.publish(&w);
            release.wait();
            assert!(refused);
        });
        drop(w);
        assert!(f.read(&r).is_none());

        f.publish(&r);
        let guard = r.state.lock().unwrap();
        assert!(f.read(&r).is_none()); // try_lock, no deadlock with diagnostic reader
        drop(guard);
        assert!(f.read(&r).is_some());
        // Maintenance invalidates even if no file is removed.
        {
            let _maintenance = r.begin();
            assert!(f.read(&r).is_none());
        }
        assert!(f.read(&r).is_none());
    }

    #[test]
    fn c1_generation_overflow_and_poison_never_reenable_observation() {
        let f = Fixture::new();
        let r = Registry::new();
        f.publish(&r);
        r.state.lock().unwrap().generation = MAX_GENERATION;
        let w = r.begin();
        assert!(f.verify(&r, &w).unwrap().is_none());
        drop(w);
        assert!(f.read(&r).is_none());
        let r = Registry::new();
        f.publish(&r);
        let _ = std::panic::catch_unwind(|| {
            let _g = r.state.lock().unwrap();
            panic!("synthetic poison");
        });
        let w = r.begin();
        assert!(f.verify(&r, &w).unwrap().is_none());
        drop(w);
        assert!(f.read(&r).is_none());
    }

    #[test]
    fn c1_wrong_descriptor_position_and_failed_verification_never_refresh() {
        let f = Fixture::new();
        let r = Registry::new();
        let w = r.begin();
        let mut file = File::open(f.path()).unwrap();
        file.seek(SeekFrom::Start(4)).unwrap();
        let before = file.metadata().unwrap();
        assert!(r
            .verify_readback(&w, &f.root, &f.model, &mut file, &before)
            .is_err());
        drop(w);
        assert!(f.read(&r).is_none());
    }
    #[test]
    fn c1_second_verification_fences_older_candidate_and_reader() {
        let f = Fixture::new();
        let r = Registry::new();
        let w = r.begin();
        let old = f.verify(&r, &w).unwrap().unwrap();
        let new = f.verify(&r, &w).unwrap().unwrap();
        let expected = new.stored.observation.clone();
        new.publish(&w);
        old.publish(&w);
        drop(w);
        assert_eq!(f.read(&r), Some(expected));
        // Recreate the actual two-phase read boundary: a valid snapshot
        // and stat check followed by a concurrent maintenance mutation.
        let snapshot = r
            .state
            .lock()
            .unwrap()
            .latest
            .as_ref()
            .unwrap()
            .evidence
            .clone();
        assert!(snapshot.binding.current(
            &snapshot.observation.sha256,
            snapshot.observation.size_bytes
        ));
        std::thread::scope(|s| {
            s.spawn(|| {
                let _gc = r.begin();
            })
            .join()
            .unwrap();
        });
        assert!(r.confirm_read(snapshot).is_none());
    }
    #[test]
    fn c1_root_identity_and_monotonic_future_are_not_reusable() {
        let f = Fixture::new();
        let r = Registry::new();
        let first = f.publish(&r);
        let tick = r
            .state
            .lock()
            .unwrap()
            .latest
            .as_ref()
            .unwrap()
            .evidence
            .tick;
        assert!(r
            .read_at(
                &f.root,
                first.verified_at_ms,
                tick - Duration::from_millis(1)
            )
            .is_none());
        assert!(f.read(&r).is_none());
        f.publish(&r);
        let other = Fixture::new();
        assert!(other.read(&r).is_none());
        assert!(f.read(&r).is_none());
        f.publish(&r);
        // Keep the old directory inode alive; a replacement with identical
        // content must not inherit its proof.
        let old = f.root.with_extension("old");
        fs::rename(&f.root, &old).unwrap();
        fs::create_dir(&f.root).unwrap();
        fs::write(f.path(), &f.bytes).unwrap();
        assert!(f.read(&r).is_none());
        fs::remove_dir_all(old).unwrap();
    }
    #[test]
    fn c1_partial_file_events_and_watch_read_failure_are_fail_closed() {
        use std::os::fd::OwnedFd;
        let f = Fixture::new();
        let r = Registry::new();
        f.publish(&r);
        let partial = f.root.join(format!("{}.gguf.partial", f.model.sha256));
        fs::write(&partial, b"synthetic partial").unwrap();
        assert!(f.read(&r).is_none());
        let w = r.begin();
        assert!(f.verify(&r, &w).unwrap().is_none());
        drop(w);
        fs::remove_file(partial).unwrap();
        f.publish(&r);
        // Any non-EAGAIN result (including a broken/unsupported watch)
        // cannot be treated as evidence. /dev/null returns EOF.
        r.state.lock().unwrap().latest.as_mut().unwrap().watch =
            Watch(OwnedFd::from(File::open("/dev/null").unwrap()));
        assert!(f.read(&r).is_none());
        assert!(f.read(&r).is_none());
    }
    #[test]
    fn c3_snapshot_uses_original_cache_evidence_and_drops_expired_or_mutated() {
        let f = Fixture::new();
        let r = Registry::new();
        let original = f.publish(&r);
        let now = system_unix_ms().unwrap();
        let render = |proof, wall| {
            crate::android_runtime_observation::synthetic_cache_projection(proof, wall)
        };
        let json = render(f.read(&r), Some(now));
        assert_eq!(
            json["cache_observation"],
            serde_json::to_value(&original).unwrap()
        );
        assert_eq!(json["cache_observed_at_ms"], now);
        assert!(json["current_session"].is_null());
        assert!(json["verified_digest"].is_null());
        assert!(json["coordinator_readiness"].is_null());
        assert!(json["resource_revisions"]["applied_revision"].is_null());
        for time in [
            None,
            Some(original.verified_at_ms - 1),
            Some(original.valid_until_ms),
        ] {
            assert!(render(Some(original.clone()), time)["cache_observation"].is_null());
        }
        let entered = Barrier::new(2);
        let release = Barrier::new(2);
        std::thread::scope(|threads| {
            threads.spawn(|| {
                let _gc = r.begin();
                entered.wait();
                release.wait();
            });
            entered.wait();
            let json = render(f.read(&r), Some(system_unix_ms().unwrap()));
            release.wait();
            assert!(json["cache_observation"].is_null());
        });
        assert!(render(f.read(&r), Some(system_unix_ms().unwrap()))["cache_observation"].is_null());
    }
}
