//! Durable uncertainty fence for the two Android update records.
//! No secret is written outside the system credential store.
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::Path;
use std::sync::Mutex;

#[cfg(target_os = "android")]
static GATE: Mutex<bool> = Mutex::new(false);
const ERROR: &str = "Dziennik aktualizacji wymaga uzgodnienia";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum State {
    Uninitialized,
    Empty,
    Present,
    Uncertain,
}

fn state(dir: &Path) -> Result<State, String> {
    let dir_meta = fs::symlink_metadata(dir).map_err(|_| ERROR)?;
    if !dir_meta.is_dir() || dir_meta.permissions().mode() & 0o077 != 0 {
        return Err(ERROR.into());
    }
    match fs::symlink_metadata(dir.join("state.stage")) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        _ => return Err(ERROR.into()),
    }
    committed_state(dir)
}

fn committed_state(dir: &Path) -> Result<State, String> {
    let path = dir.join("state.v1");
    let m = match fs::symlink_metadata(&path) {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(State::Uninitialized),
        Err(_) => return Err(ERROR.into()),
    };
    if !m.is_file() || m.permissions().mode() & 0o077 != 0 || m.len() != 1 {
        return Err(ERROR.into());
    }
    let mut value = Vec::new();
    File::open(path)
        .map_err(|_| ERROR)?
        .take(2)
        .read_to_end(&mut value)
        .map_err(|_| ERROR)?;
    match value.as_slice() {
        b"E" => Ok(State::Empty),
        b"P" => Ok(State::Present),
        b"U" => Ok(State::Uncertain),
        _ => Err(ERROR.into()),
    }
}

fn set_state(dir: &Path, next: State) -> Result<(), String> {
    if next == State::Uninitialized {
        return Err(ERROR.into());
    }
    let stage = dir.join("state.stage");
    let mut f = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&stage)
        .map_err(|_| ERROR)?;
    f.write_all(match next {
        State::Empty => b"E",
        State::Present => b"P",
        State::Uncertain => b"U",
        State::Uninitialized => return Err(ERROR.into()),
    })
    .map_err(|_| ERROR)?;
    f.sync_all().map_err(|_| ERROR)?;
    File::open(dir)
        .and_then(|f| f.sync_all())
        .map_err(|_| ERROR)?;
    fs::rename(stage, dir.join("state.v1")).map_err(|_| ERROR)?;
    File::open(dir)
        .and_then(|f| f.sync_all())
        .map_err(|_| ERROR.into())
}

trait Store {
    fn read(&self) -> Result<Option<String>, String>;
    fn insert(&self, raw: &str) -> Result<(), String>;
    fn delete(&self, raw: &str) -> Result<(), String>;
}

fn checked_read(dir: &Path, store: &impl Store) -> Result<Option<String>, String> {
    let phase = state(dir)?;
    if matches!(phase, State::Uncertain | State::Uninitialized) {
        return Err(ERROR.into());
    }
    let value = store.read()?;
    match (phase, value.is_some()) {
        (State::Empty, false) | (State::Present, true) => Ok(value),
        _ => Err(ERROR.into()),
    }
}

// A baseline is allowed only with independently verified identity and
// reconciliation evidence. Never repair an uncertain or existing record.
#[derive(Clone, Copy)]
struct BaselineEvidence {
    authenticated_idle: bool,
    installer_reconciled: bool,
    identity_bound: bool,
}

fn initialize_empty(
    dir: &Path,
    store: &impl Store,
    evidence: BaselineEvidence,
) -> Result<(), String> {
    if !evidence.authenticated_idle || !evidence.installer_reconciled || !evidence.identity_bound {
        return Err(ERROR.into());
    }
    match state(dir)? {
        State::Uninitialized => {
            if store.read()?.is_some() {
                return Err(ERROR.into());
            }
            set_state(dir, State::Empty)
        }
        State::Empty => {
            if checked_read(dir, store)?.is_none() {
                Ok(())
            } else {
                Err(ERROR.into())
            }
        }
        _ => Err(ERROR.into()),
    }
}

const PAIR_MARKER: &str = "credential-pair.v1";
const PAIR_INTENT: &str = "credential-pair.intent";
const PAIR_STAGE: &str = "credential-pair.stage";
const PAIR_ID_LEN: usize = 96;
const NONCE_LEN: usize = 32;
const INTENT_LEN: usize = PAIR_ID_LEN + 64;

fn pair_id(root: &Path) -> Result<Option<String>, String> {
    match fs::symlink_metadata(root.join(PAIR_STAGE)) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        _ => return Err(ERROR.into()),
    }
    let id = read_pair_record(&root.join(PAIR_MARKER))?;
    if id.is_some() {
        // Re-establish durability if the previous process died after rename.
        sync_dir(root)?;
    }
    Ok(id)
}

fn read_pair_record(path: &Path) -> Result<Option<String>, String> {
    read_hex_record(path, PAIR_ID_LEN)
}

fn read_intent(root: &Path) -> Result<Option<String>, String> {
    read_hex_record(&root.join(PAIR_INTENT), INTENT_LEN)
}

fn read_hex_record(path: &Path, length: usize) -> Result<Option<String>, String> {
    match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Ok(meta) if meta.is_file() && meta.len() == length as u64
            && meta.permissions().mode() & 0o077 == 0 => (),
        _ => return Err(ERROR.into()),
    }
    let mut bytes = Vec::new();
    File::open(path).map_err(|_| ERROR)?.take((length + 1) as u64)
        .read_to_end(&mut bytes).map_err(|_| ERROR)?;
    if bytes.len() != length || !bytes.iter().all(|&b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err(ERROR.into());
    }
    String::from_utf8(bytes).map(Some).map_err(|_| ERROR.into())
}

fn valid_pair_id(bytes: &[u8]) -> bool {
    bytes.len() == PAIR_ID_LEN
        && bytes.iter().all(|&b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn sync_dir(dir: &Path) -> Result<(), String> {
    File::open(dir).and_then(|file| file.sync_all()).map_err(|_| ERROR.into())
}

fn available_pair(root: &Path) -> Result<String, String> {
    if read_intent(root)?.is_some() {
        return Err(ERROR.into());
    }
    pair_id(root)?.ok_or_else(|| ERROR.into())
}

#[cfg_attr(not(target_os = "android"), allow(dead_code))]
const PAIR_INTENT_NEXT: &str = "credential-pair.intent.next";

/// Compares a saved pairing intent with the current attempt. An intent left
/// by an attempt that never reached the server (no stage, no committed pair)
/// is moved to the current app version, keeping its nonce so that a fence
/// the coordinator may already hold still matches (#908).
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
fn reconcile_intent(root: &Path, intent: &str, marker: &str, baseline: &str) -> Result<bool, String> {
    let (nonce, digest) = intent[..PAIR_ID_LEN].split_at(NONCE_LEN);
    if digest != marker {
        return Err(format!("{ERROR}: zapisana wcześniejsza próba uzgodnienia dotyczy innego tokenu"));
    }
    if intent[PAIR_ID_LEN..] == *baseline {
        return Ok(false);
    }
    if read_pair_record(&root.join(PAIR_STAGE))?.is_some()
        || read_pair_record(&root.join(PAIR_MARKER))?.is_some()
    {
        return Err(format!(
            "{ERROR}: częściowo zapisana próba uzgodnienia z innej wersji aplikacji"
        ));
    }
    let next = root.join(PAIR_INTENT_NEXT);
    match fs::remove_file(&next) {
        Ok(()) => (),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Err(_) => return Err(ERROR.into()),
    }
    write_pair_record(&next, &format!("{nonce}{digest}{baseline}"))?;
    fs::rename(&next, root.join(PAIR_INTENT)).map_err(|_| ERROR)?;
    sync_dir(root)?;
    Ok(true)
}

fn write_pair_record(path: &Path, identity: &str) -> Result<(), String> {
    let mut record = OpenOptions::new().write(true).create_new(true).mode(0o600)
        .open(path).map_err(|_| ERROR)?;
    record.write_all(identity.as_bytes()).map_err(|_| ERROR)?;
    record.sync_all().map_err(|_| ERROR.into())
}

fn initialize_pair(
    root: &Path, hold_dir: &Path, install_dir: &Path,
    hold: &impl Store, install: &impl Store, identity: &str, evidence: BaselineEvidence,
) -> Result<(), String> {
    initialize_pair_with_sync(root, hold_dir, install_dir, hold, install, identity, evidence, sync_dir)
}

fn initialize_pair_with_sync(
    root: &Path, hold_dir: &Path, install_dir: &Path, hold: &impl Store, install: &impl Store,
    identity: &str, evidence: BaselineEvidence, sync_root: impl Fn(&Path) -> Result<(), String>,
) -> Result<(), String> {
    if !evidence.authenticated_idle || !evidence.installer_reconciled
        || !evidence.identity_bound || !valid_pair_id(identity.as_bytes())
    {
        return Err(ERROR.into());
    }
    let stage = root.join(PAIR_STAGE);
    if let Some(staged) = read_pair_record(&stage)? {
        if staged != identity || read_intent(root)?.as_deref().map(|record| &record[..PAIR_ID_LEN]) != Some(identity)
            || read_pair_record(&root.join(PAIR_MARKER))?.is_some()
            || !matches!(state(hold_dir)?, State::Uninitialized | State::Empty)
            || !matches!(state(install_dir)?, State::Uninitialized | State::Empty)
            || hold.read()?.is_some() || install.read()?.is_some()
        {
            return Err(ERROR.into());
        }
        File::open(&stage).and_then(|file| file.sync_all()).map_err(|_| ERROR)?;
        sync_root(root)?;
    } else {
        if let Some(committed) = pair_id(root)? {
            return if committed == identity && checked_read(hold_dir, hold)?.is_none()
                && checked_read(install_dir, install)?.is_none() { Ok(()) } else { Err(ERROR.into()) };
        }
        if state(hold_dir)? != State::Uninitialized || state(install_dir)? != State::Uninitialized
            || hold.read()?.is_some() || install.read()?.is_some()
        {
            return Err(ERROR.into());
        }
        write_pair_record(&stage, identity)?;
        sync_root(root)?;
    }
    initialize_empty(hold_dir, hold, evidence)?;
    initialize_empty(install_dir, install, evidence)?;
    if checked_read(hold_dir, hold)?.is_some() || checked_read(install_dir, install)?.is_some() {
        return Err(ERROR.into());
    }
    fs::rename(stage, root.join(PAIR_MARKER)).map_err(|_| ERROR)?;
    sync_root(root)
}

fn checked_insert(dir: &Path, store: &impl Store, raw: &str) -> Result<(), String> {
    if checked_read(dir, store)?.is_some() {
        return Err(ERROR.into());
    }
    set_state(dir, State::Uncertain)?;
    store.insert(raw)?;
    if store.read()?.as_deref() != Some(raw) {
        return Err(ERROR.into());
    }
    set_state(dir, State::Present)
}

// The STOP slot is write-once in #325. Only a joined STOP may create it.
// Absence is not recovery evidence. Never adopt orphan ciphertext.
#[derive(Debug, PartialEq, Eq)]
enum StopWriteError { Conflict, Uncertain }
impl From<String> for StopWriteError {
    fn from(_: String) -> Self { Self::Uncertain }
}
const STOP_DELETE_INTENT: &str = "stop-delete.intent";
const STOP_DELETE_STAGE: &str = "stop-delete.stage";
const STOP_BINDING_LEN: usize = 192;

fn read_stop_binding(path: &Path) -> Result<Option<String>, String> {
    use sha2::{Digest, Sha256};
    let Some(record) = read_hex_record(path, STOP_BINDING_LEN)? else { return Ok(None); };
    if record[128..] != crate::hexfmt::hex(Sha256::digest(record[..128].as_bytes())) {
        return Err(ERROR.into());
    }
    Ok(Some(record))
}

fn stop_intent(dir: &Path) -> Result<Option<String>, String> {
    state(dir)?; // validate private directory and state staging
    match fs::symlink_metadata(dir.join(STOP_DELETE_STAGE)) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        _ => return Err(ERROR.into()),
    }
    read_stop_binding(&dir.join(STOP_DELETE_INTENT))
}

// A durable intent is retained as a tombstone until the next publication.
// The caller holds the shared journal gate. No raw STOP or receipt is persisted.
fn stop_compare_delete(
    dir: &Path, store: &impl Store, raw: &str,
    receipt: &crate::android_native_stop_outbox::VerifiedStopReceipt,
) -> Result<(), StopWriteError> {
    let binding = receipt.deletion_binding(raw).map_err(|_| StopWriteError::Conflict)?;
    let phase = state(dir)?;
    let current = store.read()?;
    if current.as_deref().is_some_and(|value| value != raw) {
        return Err(StopWriteError::Conflict);
    }
    let stage = dir.join(STOP_DELETE_STAGE);
    let intent = read_stop_binding(&dir.join(STOP_DELETE_INTENT))?;
    if let Some(staged) = read_stop_binding(&stage)? {
        // A crash before publication may leave a fully written stage. Revalidate
        // the exact report using a fresh receipt before promoting it.
        if intent.is_some() || phase != State::Present || current.as_deref() != Some(raw)
            || staged[..64] != binding[..64] {
            return Err(StopWriteError::Uncertain);
        }
        File::open(&stage).and_then(|f| f.sync_all()).map_err(|_| ERROR.to_owned())?;
        sync_dir(dir)?;
        fs::rename(&stage, dir.join(STOP_DELETE_INTENT)).map_err(|_| ERROR.to_owned())?;
    } else {
        match intent {
            Some(ref previous) if previous[..64] != binding[..64] => return Err(StopWriteError::Conflict),
            Some(_) if matches!(phase, State::Present | State::Empty) => (),
            None if phase == State::Present && current.as_deref() == Some(raw) => {
                write_pair_record(&stage, &binding)?;
                sync_dir(dir)?;
                fs::rename(&stage, dir.join(STOP_DELETE_INTENT)).map_err(|_| ERROR.to_owned())?;
            }
            _ => return Err(StopWriteError::Uncertain),
        }
    }
    sync_dir(dir)?;
    let persisted = stop_intent(dir)?.ok_or_else(|| ERROR.to_owned())?;
    if persisted[..64] != binding[..64] { return Err(StopWriteError::Uncertain); }
    match (phase, current) {
        (State::Present, Some(_)) => store.delete(raw)?,
        (State::Present | State::Empty, None) => (),
        _ => return Err(StopWriteError::Uncertain),
    }
    stop_finish_delete(dir, store, &persisted)?;
    Ok(())
}

fn stop_finish_delete(dir: &Path, store: &impl Store, binding: &str) -> Result<(), String> {
    if store.read()?.is_some() || stop_intent(dir)?.as_deref() != Some(binding) {
        return Err(ERROR.into());
    }
    match state(dir)? {
        State::Present => set_state(dir, State::Empty)?,
        State::Empty => (),
        _ => return Err(ERROR.into()),
    }
    sync_dir(dir)?;
    if state(dir)? != State::Empty || stop_intent(dir)?.as_deref() != Some(binding)
        || store.read()?.is_some() { return Err(ERROR.into()); }
    Ok(())
}

fn stop_read(dir: &Path, store: &impl Store) -> Result<String, String> {
    if state(dir)? != State::Present || stop_intent(dir)?.is_some() { return Err(ERROR.into()); }
    let raw = checked_read(dir, store)?.ok_or_else(|| ERROR.to_owned())?;
    sync_dir(dir)?;
    Ok(raw)
}
// A never-written slot is not STOP evidence. Orphan ciphertext and
// interrupted publication must remain blocked.
fn stop_recovery_read(dir: &Path, store: &impl Store) -> Result<Option<String>, String> {
    use sha2::{Digest, Sha256};
    let state_stage = dir.join("state.stage");
    match fs::symlink_metadata(&state_stage) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Ok(meta) if meta.is_file() && meta.len() == 1 && meta.permissions().mode() & 0o077 == 0 => {
            let dir_meta = fs::symlink_metadata(dir).map_err(|_| ERROR)?;
            let previous = fs::symlink_metadata(dir.join("state.v1")).map_err(|_| ERROR)?;
            if !dir_meta.is_dir() || dir_meta.permissions().mode() & 0o077 != 0
                || !previous.is_file() || previous.len() != 1 || previous.permissions().mode() & 0o077 != 0
                || fs::read(dir.join("state.v1")).map_err(|_| ERROR)? != b"P"
                || fs::read(&state_stage).map_err(|_| ERROR)? != b"E"
                || read_stop_binding(&dir.join(STOP_DELETE_INTENT))?.is_none()
                || !matches!(fs::symlink_metadata(dir.join(STOP_DELETE_STAGE)), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
                || store.read()?.is_some() {
                return Err(ERROR.into());
            }
            File::open(&state_stage).and_then(|f| f.sync_all()).map_err(|_| ERROR)?;
            sync_dir(dir)?;
            fs::rename(&state_stage, dir.join("state.v1")).map_err(|_| ERROR)?;
            sync_dir(dir)?;
        }
        _ => return Err(ERROR.into()),
    }
    // A fully written but unpublished intent is not authorization to delete.
    // Return only the exact still-present report for fresh receipt validation.
    if state(dir)? == State::Present {
        if let Some(staged) = read_stop_binding(&dir.join(STOP_DELETE_STAGE))? {
            if read_stop_binding(&dir.join(STOP_DELETE_INTENT))?.is_some() {
                return Err(ERROR.into());
            }
            let raw = store.read()?.ok_or_else(|| ERROR.to_owned())?;
            if staged[..64] != crate::hexfmt::hex(Sha256::digest(raw.as_bytes())) {
                return Err(ERROR.into());
            }
            return Ok(Some(raw));
        }
    }
    let intent = stop_intent(dir)?;
    match state(dir)? {
        State::Uninitialized if intent.is_none() && store.read()?.is_none() => Ok(None),
        State::Present if intent.is_none() => stop_read(dir, store).map(Some),
        State::Present | State::Empty if intent.is_some() => {
            let binding = intent.ok_or_else(|| ERROR.to_owned())?;
            sync_dir(dir)?;
            match store.read()? {
                None => { stop_finish_delete(dir, store, &binding)?; Ok(None) }
                Some(raw) if state(dir)? == State::Present
                    && binding[..64] == crate::hexfmt::hex(Sha256::digest(raw.as_bytes())) => Ok(Some(raw)),
                _ => Err(ERROR.into()),
            }
        }
        _ => Err(ERROR.into()),
    }
}
fn stop_registration_clear(dir: &Path, store: &impl Store) -> Result<(), String> {
    match fs::symlink_metadata(dir) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            if store.read()?.is_none() { Ok(()) } else { Err(ERROR.into()) }
        }
        Ok(_) if stop_recovery_read(dir, store)?.is_none() => Ok(()),
        _ => Err(ERROR.into()),
    }
}
fn stop_insert(dir: &Path, store: &impl Store, raw: &str) -> Result<(), StopWriteError> {
    let intent = stop_intent(dir)?;
    match state(dir)? {
        State::Present => {
            if stop_read(dir, store)? != raw { return Err(StopWriteError::Conflict); }
            return Ok(());
        }
        State::Uninitialized if intent.is_none() => {
            if store.read()?.is_some() { return Err(StopWriteError::Uncertain); }
        }
        State::Empty if intent.is_some() => {
            use sha2::{Digest, Sha256};
            if store.read()?.is_some() { return Err(StopWriteError::Uncertain); }
            if !raw.starts_with("STOP2\n") || intent.as_deref().ok_or_else(|| ERROR.to_owned())?[..64] == crate::hexfmt::hex(Sha256::digest(raw.as_bytes())) {
                return Err(StopWriteError::Conflict);
            }
        }
        _ => return Err(StopWriteError::Uncertain),
    }
    set_state(dir, State::Uncertain)?;
    if intent.is_some() {
        fs::remove_file(dir.join(STOP_DELETE_INTENT)).map_err(|_| ERROR.to_owned())?;
        sync_dir(dir)?;
    }
    store.insert(raw)?;
    if store.read()?.as_deref() != Some(raw) { return Err(StopWriteError::Uncertain); }
    set_state(dir, State::Present)?;
    Ok(())
}
fn stop_locked(gate: &Mutex<bool>, operation: impl FnOnce() -> Result<(), StopWriteError>)
    -> Result<(), StopWriteError> {
    let mut guard = gate.lock().map_err(|_| StopWriteError::Uncertain)?;
    if *guard { return Err(StopWriteError::Uncertain); }
    let result = operation();
    if result == Err(StopWriteError::Uncertain) { *guard = true; }
    result
}

const RELEASE_INTENT: &str = "update-release.intent";
const RELEASE_STAGE: &str = "update-release.stage";
const RELEASE_LEN: usize = 2 + 64 * 3;

#[derive(Clone, Copy)]
pub(crate) enum InstallOutcome {
    Installed,
    Cancelled,
}

impl InstallOutcome {
    pub(crate) fn label(self) -> &'static str {
        match self {
            Self::Installed => "installed_confirmed",
            Self::Cancelled => "installation_cancelled",
        }
    }
}

fn release_digest(value: &str) -> String {
    use sha2::{Digest, Sha256};
    crate::hexfmt::hex(Sha256::digest(value.as_bytes()))
}

fn release_binding(pair: &str, hold: &str, install: &str, outcome: InstallOutcome) -> String {
    let kind = match outcome {
        InstallOutcome::Installed => "01",
        InstallOutcome::Cancelled => "02",
    };
    format!("{kind}{}{}{}", release_digest(pair), release_digest(hold), release_digest(install))
}

fn release_stage_exists(root: &Path) -> Result<bool, String> {
    match fs::symlink_metadata(root.join(RELEASE_STAGE)) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Ok(meta) if meta.is_file() && meta.permissions().mode() & 0o077 == 0
            && meta.len() <= RELEASE_LEN as u64 => Ok(true),
        _ => Err(ERROR.into()),
    }
}

fn release_in_progress(root: &Path) -> Result<bool, String> {
    Ok(release_stage_exists(root)? || read_hex_record(&root.join(RELEASE_INTENT), RELEASE_LEN)?.is_some())
}

fn discard_release_stage(
    root: &Path, hold_dir: &Path, install_dir: &Path, hold: &impl Store, install: &impl Store,
) -> Result<(), String> {
    if read_hex_record(&root.join(RELEASE_INTENT), RELEASE_LEN)?.is_some()
        || checked_read(hold_dir, hold)?.is_none() || checked_read(install_dir, install)?.is_none()
    {
        return Err(ERROR.into());
    }
    // No deletion is allowed before the intent rename and directory fsync.
    // A partial staging write can be discarded and the server proof requested again.
    fs::remove_file(root.join(RELEASE_STAGE)).map_err(|_| ERROR)?;
    sync_dir(root)
}

fn release_slot_snapshot(dir: &Path, store: &impl Store, digest: &str) -> Result<Option<String>, String> {
    let dir_meta = fs::symlink_metadata(dir).map_err(|_| ERROR)?;
    if !dir_meta.is_dir() || dir_meta.permissions().mode() & 0o077 != 0 {
        return Err(ERROR.into());
    }
    let raw = store.read()?;
    match (committed_state(dir)?, raw.as_deref()) {
        (State::Present, Some(value)) if release_digest(value) == digest => (),
        (State::Present | State::Empty, None) => (),
        _ => return Err(ERROR.into()),
    }
    let stage = dir.join("state.stage");
    match fs::symlink_metadata(&stage) {
        Ok(meta) if raw.is_none() && meta.is_file() && meta.len() <= 1
            && meta.permissions().mode() & 0o077 == 0 => {
            let value = fs::read(&stage).map_err(|_| ERROR)?;
            if !value.is_empty() && value != b"E" { return Err(ERROR.into()); }
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        _ => return Err(ERROR.into()),
    }
    Ok(raw)
}

fn release_slot(dir: &Path, store: &impl Store, digest: &str) -> Result<(), String> {
    if let Some(raw) = release_slot_snapshot(dir, store, digest)? {
        store.delete(&raw)?;
    }
    if store.read()?.is_some() { return Err(ERROR.into()); }
    let stage = dir.join("state.stage");
    if stage.exists() {
        // Only a staged Empty transition for this exact deletion is allowed.
        fs::remove_file(&stage).map_err(|_| ERROR)?;
        sync_dir(dir)?;
    }
    match state(dir)? {
        State::Present => set_state(dir, State::Empty)?,
        State::Empty => (),
        _ => return Err(ERROR.into()),
    }
    sync_dir(dir)?;
    if checked_read(dir, store)?.is_some() { return Err(ERROR.into()); }
    Ok(())
}

fn finish_release_intent(
    root: &Path, pair: &str, hold_dir: &Path, install_dir: &Path,
    hold: &impl Store, install: &impl Store,
) -> Result<Option<InstallOutcome>, String> {
    let Some(binding) = read_hex_record(&root.join(RELEASE_INTENT), RELEASE_LEN)? else {
        if release_stage_exists(root)? {
            discard_release_stage(root, hold_dir, install_dir, hold, install)?;
        }
        return Ok(None);
    };
    if release_stage_exists(root)? || binding[2..66] != release_digest(pair) {
        return Err(ERROR.into());
    }
    let outcome = match &binding[..2] {
        "01" => InstallOutcome::Installed,
        "02" => InstallOutcome::Cancelled,
        _ => return Err(ERROR.into()),
    };
    // Fence both records before modifying either. A newer record is never
    // affected by a historical intent, even if only one record still exists.
    release_slot_snapshot(hold_dir, hold, &binding[66..130])?;
    release_slot_snapshot(install_dir, install, &binding[130..])?;
    sync_dir(root)?;
    release_slot(hold_dir, hold, &binding[66..130])?;
    release_slot(install_dir, install, &binding[130..])?;
    fs::remove_file(root.join(RELEASE_INTENT)).map_err(|_| ERROR)?;
    sync_dir(root)?;
    Ok(Some(outcome))
}

// Storing a token again (nothing saved) must not be blocked by a journal pair
// that holds no hold and no install record; replacing a saved token is already
// allowed with that pair.
fn registration_slots_clear(
    root: &Path, hold_dir: &Path, install_dir: &Path, hold: &impl Store, install: &impl Store,
) -> Result<(), String> {
    if read_intent(root)?.is_some() || release_in_progress(root)? {
        return Err(ERROR.into());
    }
    let paired = pair_id(root)?.is_some();
    for (path, store) in [(hold_dir, hold as &dyn Store), (install_dir, install as &dyn Store)] {
        match fs::symlink_metadata(path) {
            Err(err) if !paired && err.kind() == std::io::ErrorKind::NotFound => (),
            Ok(_) if state(path)? == (if paired { State::Empty } else { State::Uninitialized }) => (),
            _ => return Err(ERROR.into()),
        }
        if store.read()?.is_some() {
            return Err(ERROR.into());
        }
    }
    Ok(())
}

#[cfg(test)]
fn checked_delete(dir: &Path, store: &impl Store, raw: &str) -> Result<(), String> {
    if checked_read(dir, store)?.as_deref() != Some(raw) {
        return Err(ERROR.into());
    }
    set_state(dir, State::Uncertain)?;
    store.delete(raw)?;
    if store.read()?.is_some() {
        return Err(ERROR.into());
    }
    set_state(dir, State::Empty)
}

#[cfg(target_os = "android")]
mod android {
    use super::*;
    use crate::credential_vault::{self, Slot};
    struct Native(Slot);
    impl Store for Native {
        fn read(&self) -> Result<Option<String>, String> {
            credential_vault::journals::read(self.0).map_err(|_| ERROR.into())
        }
        fn insert(&self, raw: &str) -> Result<(), String> {
            credential_vault::journals::insert(self.0, raw).map_err(|_| ERROR.into())
        }
        fn delete(&self, raw: &str) -> Result<(), String> {
            credential_vault::journals::delete_expected(self.0, raw).map_err(|_| ERROR.into())
        }
    }
    fn slot_path(root: &Path, slot: Slot) -> std::path::PathBuf {
        root.join(match slot {
            Slot::PendingHold => "credential-pending-hold",
            Slot::PendingInstall => "credential-pending-install",
            Slot::NativeStop => "native-stop-outbox-v2",
        })
    }

    fn dir(root: &Path, slot: Slot) -> Result<std::path::PathBuf, String> {
        use std::os::unix::fs::DirBuilderExt;
        let path = slot_path(root, slot);
        match fs::DirBuilder::new().mode(0o700).create(&path) {
            Ok(()) => (),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => (),
            Err(_) => return Err(ERROR.into()),
        }
        sync_dir(root)?;
        Ok(path)
    }
    pub(crate) fn check_registration_storage() -> Result<(), String> {
        let guard = GATE.lock().map_err(|_| ERROR)?;
        let root = crate::android_worker_token_store::journal_root()?;
        if *guard {
            return Err(ERROR.into());
        }
        stop_registration_clear(&slot_path(&root, Slot::NativeStop), &NativeStop)?;
        registration_slots_clear(
            &root, &slot_path(&root, Slot::PendingHold), &slot_path(&root, Slot::PendingInstall),
            &Native(Slot::PendingHold), &Native(Slot::PendingInstall),
        )
    }

    pub(crate) fn check_credential_rotation() -> Result<(), String> {
        let guard = GATE.lock().map_err(|_| ERROR)?;
        let root = crate::android_worker_token_store::journal_root()?;
        if *guard || read_intent(&root)?.is_some() || release_in_progress(&root)? {
            return Err(ERROR.into());
        }
        Ok(())
    }

    fn authorization_marker(
        server: &str, worker_id: &str, token: &str, nonce: &str,
    ) -> Result<String, String> {
        use sha2::{Digest, Sha256};

        let origin = reqwest::Url::parse(server).map_err(|_| ERROR)?.origin().ascii_serialization();
        // Canonical HTTPS origin, Worker identity, token digest and coordinator
        // nonce form one durable binding. No machine token goes to disk.
        Ok(crate::hexfmt::hex(Sha256::digest(
            [origin.as_bytes(), worker_id.as_bytes(), &Sha256::digest(token.as_bytes()), nonce.as_bytes()]
                .join(&0),
        )))
    }

    pub(crate) struct JournalBaseline(u64);

    impl JournalBaseline {
        pub(crate) fn inspect() -> Result<Self, String> {
            let evidence = crate::android_update_install_evidence::collect(None)
                .map_err(|e| format!("stan instalatora Androida: {e}"))?;
            let version = evidence.identity().long_version_code;
            if let Some(reason) = evidence.baseline_rejection(version) {
                return Err(format!("{ERROR}: {reason}"));
            }
            Ok(Self(version))
        }

        pub(crate) fn version(&self) -> u64 { self.0 }
    }

    pub(crate) fn needs_initialization() -> Result<bool, String> {
        let guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard { return Err(ERROR.into()); }
        let root = crate::android_worker_token_store::journal_root()?;
        Ok(read_intent(&root)?.is_some() || pair_id(&root)?.is_none())
    }

    // Snapshot and persist the original nonce before contacting the coordinator.
    // A restart must use the same native baseline version and identity.
    pub(crate) fn prepare_reconciliation(
        server: &str, worker_id: &str, expectation: &JournalBaseline,
    ) -> Result<(String, String, bool), String> {
        let _credentials = crate::credential_change_gate()?;
        let token = crate::token_entry()?.get_password(server, worker_id)?;
        let guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard { return Err(format!("{ERROR}: trwa inna operacja dziennika")); }
        let root = crate::android_worker_token_store::journal_root()?;
        let path = root.join(PAIR_INTENT);
        if let Some(intent) = read_intent(&root)? {
            let nonce = &intent[..NONCE_LEN];
            let marker = authorization_marker(server, worker_id, &token, nonce)?;
            reconcile_intent(&root, &intent, &marker, &baseline_digest(expectation))?;
            File::open(&path).and_then(|file| file.sync_all()).map_err(|_| ERROR)?;
            sync_dir(&root)?;
            // A committed pair retries only the coordinator completion call.
            let stage = read_pair_record(&root.join(PAIR_STAGE))?;
            if let Some(committed) = read_pair_record(&root.join(PAIR_MARKER))? {
                if stage.is_some() || committed != intent[..PAIR_ID_LEN] {
                    return Err(ERROR.into());
                }
                return Ok((token, nonce.into(), true));
            }
            if stage.as_ref().is_some_and(|staged| staged != &intent[..PAIR_ID_LEN]) {
                return Err(ERROR.into());
            }
            verify_installer(expectation)?;
            return Ok((token, nonce.into(), false));
        }
        if pair_id(&root)?.is_some() {
            return Err(format!("{ERROR}: dziennik ma już zapisaną parę bez zapisanej próby"));
        }
        for slot in [Slot::PendingHold, Slot::PendingInstall] {
            if state(&dir(&root, slot)?)? != State::Uninitialized || Native(slot).read()?.is_some() {
                return Err(format!("{ERROR}: w dzienniku zostały zapisy wcześniejszej aktualizacji"));
            }
        }
        verify_installer(expectation)?;
        let nonce = crate::android_update_coordinator::random_nonce()?;
        let digest = authorization_marker(server, worker_id, &token, &nonce)?;
        write_pair_record(&path, &format!("{nonce}{digest}{}", baseline_digest(expectation)))?;
        sync_dir(&root)?;
        Ok((token, nonce, false))
    }

    fn baseline_digest(expectation: &JournalBaseline) -> String {
        use sha2::{Digest, Sha256};
        let mut digest = Sha256::new();
        digest.update(b"attested-baseline-v1");
        digest.update(expectation.version().to_be_bytes());
        crate::hexfmt::hex(digest.finalize())
    }

    fn verify_installer(expectation: &JournalBaseline) -> Result<(), String> {
        if JournalBaseline::inspect()?.version() != expectation.version() {
            return Err(ERROR.into());
        }
        Ok(())
    }

    pub(crate) fn finish_reconciliation(server: &str, worker_id: &str, token: &str) -> Result<(), String> {
        let _credentials = crate::credential_change_gate()?;
        if crate::token_entry()?.get_password(server, worker_id)? != token { return Err(ERROR.into()); }
        let guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard { return Err(ERROR.into()); }
        let root = crate::android_worker_token_store::journal_root()?;
        let path = root.join(PAIR_INTENT);
        let identity = pair_id(&root)?.ok_or(ERROR)?;
        let (nonce, digest) = identity.split_at(NONCE_LEN);
        if digest != authorization_marker(server, worker_id, token, nonce)? {
            return Err(ERROR.into());
        }
        if let Some(intent) = read_intent(&root)? {
            if intent[..PAIR_ID_LEN] != identity { return Err(ERROR.into()); }
            fs::remove_file(path).map_err(|_| ERROR)?;
        }
        sync_dir(&root)
    }

    pub(crate) fn initialize_authorized_pair(
        server: &str,
        worker_id: &str,
        authorization: &crate::android_update_coordinator::JournalInitAuthorization,
        baseline: &JournalBaseline,
    ) -> Result<(), String> {
        use crate::android_update_coordinator;

        let _credentials = crate::credential_change_gate()?;
        let token = crate::token_entry()?.get_password(server, worker_id)?;
        let mut guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard {
            return Err(ERROR.into());
        }
        if authorization.baseline_version() != Some(baseline.version())
            || !authorization.matches(server, worker_id, &token, android_update_coordinator::system_unix_ms()?)
        {
            return Err(ERROR.into());
        }
        // Require a matching terminal callback, trusted signer and exact
        // version from fresh native observations. Empty session inventory
        // is insufficient. The supplied expectation is native reconciliation data.
        verify_installer(baseline)?;
        if !authorization.matches(server, worker_id, &token, android_update_coordinator::system_unix_ms()?)
        {
            return Err(ERROR.into());
        }

        let digest = authorization_marker(server, worker_id, &token, authorization.nonce())?;
        let identity = format!("{}{digest}", authorization.nonce());
        let root = crate::android_worker_token_store::journal_root()?;
        let expected_intent = format!("{identity}{}", baseline_digest(baseline));
        if read_intent(&root)?.as_deref() != Some(expected_intent.as_str()) {
            return Err(ERROR.into());
        }
        let hold_dir = dir(&root, Slot::PendingHold)?;
        let install_dir = dir(&root, Slot::PendingInstall)?;
        let result = initialize_pair(
            &root, &hold_dir, &install_dir, &Native(Slot::PendingHold),
            &Native(Slot::PendingInstall), &identity,
            BaselineEvidence {
                authenticated_idle: true,
                installer_reconciled: true,
                identity_bound: true,
            },
        );
        if result.is_err() {
            *guard = true;
        }
        result
    }

    pub(crate) struct JournalInitCompletion {
        pub(crate) origin: String,
        pub(crate) worker_id: String,
        pub(crate) nonce: String,
        pub(crate) pair_marker: String,
    }

    pub(crate) fn completion(
        server: &str, worker_id: &str, machine_token: &str,
    ) -> Result<JournalInitCompletion, String> {
        let _credentials = crate::credential_change_gate()?;
        if crate::token_entry()?.get_password(server, worker_id)? != machine_token {
            return Err(ERROR.into());
        }
        let guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard {
            return Err(ERROR.into());
        }
        let root = crate::android_worker_token_store::journal_root()?;
        let identity = pair_id(&root)?.ok_or(ERROR)?;
        let (nonce, recorded_digest) = identity.split_at(NONCE_LEN);
        let pair_marker = authorization_marker(server, worker_id, machine_token, nonce)?;
        if recorded_digest != pair_marker
            || checked_read(&dir(&root, Slot::PendingHold)?, &Native(Slot::PendingHold))?.is_some()
            || checked_read(&dir(&root, Slot::PendingInstall)?, &Native(Slot::PendingInstall))?.is_some()
        {
            return Err(ERROR.into());
        }
        let origin = reqwest::Url::parse(server).map_err(|_| ERROR)?.origin().ascii_serialization();
        Ok(JournalInitCompletion { origin, worker_id: worker_id.into(), nonce: nonce.into(), pair_marker })
    }

    struct NativeStop;
    impl Store for NativeStop {
        fn read(&self) -> Result<Option<String>, String> {
            credential_vault::journals::stop_read()
        }
        fn insert(&self, _: &str) -> Result<(), String> {
            // The raw Store interface must never write the native STOP slot.
            Err(ERROR.into())
        }
        fn delete(&self, _: &str) -> Result<(), String> { Err(ERROR.into()) }
    }
    struct ReportableStopStore<'a>(&'a crate::android_native_stop_outbox::ReportableStop);
    impl Store for ReportableStopStore<'_> {
        fn read(&self) -> Result<Option<String>, String> { NativeStop.read() }
        fn insert(&self, raw: &str) -> Result<(), String> {
            if self.0.encoded() != raw.as_bytes() { return Err(ERROR.into()); }
            credential_vault::journals::stop_insert(self.0)
        }
        fn delete(&self, _: &str) -> Result<(), String> { Err(ERROR.into()) }
    }
    struct ReceiptStore<'a>(&'a crate::android_native_stop_outbox::VerifiedStopReceipt);
    impl Store for ReceiptStore<'_> {
        fn read(&self) -> Result<Option<String>, String> { NativeStop.read() }
        fn insert(&self, _: &str) -> Result<(), String> { Err(ERROR.into()) }
        fn delete(&self, raw: &str) -> Result<(), String> {
            credential_vault::journals::stop_delete(self.0, raw)
        }
    }

    pub(crate) fn native_stop_delete(
        raw: &str, receipt: &crate::android_native_stop_outbox::VerifiedStopReceipt,
    ) -> Result<(), crate::android_native_stop_outbox::OutboxError> {
        use crate::android_native_stop_outbox::OutboxError;
        stop_locked(&GATE, || {
            let root = crate::android_worker_token_store::journal_root()?;
            let path = dir(&root, Slot::NativeStop)?;
            stop_compare_delete(&path, &ReceiptStore(receipt), raw, receipt)
        }).map_err(|e| match e {
            StopWriteError::Conflict => OutboxError::Conflict,
            StopWriteError::Uncertain => OutboxError::Storage,
        })
    }

    pub(crate) fn native_stop_read() -> Result<Option<String>, String> {
        let guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard { return Err(ERROR.into()); }
        let root = crate::android_worker_token_store::journal_root()?;
        let path = dir(&root, Slot::NativeStop)?;
        stop_recovery_read(&path, &NativeStop)
    }

    pub(crate) fn native_stop_insert(proof: &crate::android_native_stop_outbox::ReportableStop)
        -> Result<(), crate::android_native_stop_outbox::OutboxError> {
        use crate::android_native_stop_outbox::OutboxError;
        let bytes = proof.encoded();
        let raw = std::str::from_utf8(&bytes).map_err(|_| OutboxError::Invalid)?;
        stop_locked(&GATE, || {
            let root = crate::android_worker_token_store::journal_root()?;
            let path = dir(&root, Slot::NativeStop)?;
            stop_insert(&path, &ReportableStopStore(proof), raw)
        }).map_err(|e| match e {
            StopWriteError::Conflict => OutboxError::Conflict,
            StopWriteError::Uncertain => OutboxError::Storage,
        })
    }

    fn require_pair() -> Result<std::path::PathBuf, String> {
        let root = crate::android_worker_token_store::journal_root()?;
        available_pair(&root)?;
        Ok(root)
    }

    fn require_unreleased_pair() -> Result<std::path::PathBuf, String> {
        let root = require_pair()?;
        if release_in_progress(&root)? { return Err(ERROR.into()); }
        Ok(root)
    }

    pub(crate) fn recover_install_release() -> Result<Option<InstallOutcome>, String> {
        let _credential_guard = crate::credential_change_gate()?;
        let mut guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard { return Err(ERROR.into()); }
        let root = crate::android_worker_token_store::journal_root()?;
        if !release_in_progress(&root)? { return Ok(None); }
        let pair = available_pair(&root)?;
        let hold_dir = dir(&root, Slot::PendingHold)?;
        let install_dir = dir(&root, Slot::PendingInstall)?;
        let result = finish_release_intent(
            &root, &pair, &hold_dir, &install_dir,
            &Native(Slot::PendingHold), &Native(Slot::PendingInstall),
        );
        if result.is_err() { *guard = true; }
        result
    }

    pub(crate) fn record_install_release(
        receipt: &crate::android_update_coordinator::VerifiedUpdateRelease,
        install: &crate::android_update_install_journal::PendingInstall,
        outcome: InstallOutcome,
    ) -> Result<(), String> {
        let _credential_guard = crate::credential_change_gate()?;
        let mut guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard { return Err(ERROR.into()); }
        let root = require_unreleased_pair()?;
        let pair = available_pair(&root)?;
        let hold_raw = serde_json::to_string(receipt.hold()).map_err(|_| ERROR)?;
        let install_raw = serde_json::to_string(install).map_err(|_| ERROR)?;
        let hold_dir = dir(&root, Slot::PendingHold)?;
        let install_dir = dir(&root, Slot::PendingInstall)?;
        let hold_store = Native(Slot::PendingHold);
        let install_store = Native(Slot::PendingInstall);
        if checked_read(&hold_dir, &hold_store)?.as_deref() != Some(hold_raw.as_str())
            || checked_read(&install_dir, &install_store)?.as_deref() != Some(install_raw.as_str())
        {
            return Err(ERROR.into());
        }
        let result = (|| {
            let binding = release_binding(&pair, &hold_raw, &install_raw, outcome);
            let stage = root.join(RELEASE_STAGE);
            write_pair_record(&stage, &binding)?;
            sync_dir(&root)?;
            fs::rename(stage, root.join(RELEASE_INTENT)).map_err(|_| ERROR)?;
            sync_dir(&root)?;
            if read_hex_record(&root.join(RELEASE_INTENT), RELEASE_LEN)?.as_deref() != Some(binding.as_str()) {
                return Err(ERROR.into());
            }
            finish_release_intent(&root, &pair, &hold_dir, &install_dir, &hold_store, &install_store)?
                .ok_or_else(|| ERROR.to_owned())?;
            Ok(())
        })();
        if result.is_err() { *guard = true; }
        result
    }

    pub(crate) fn read(slot: Slot) -> Result<Option<String>, String> {
        if matches!(slot, Slot::NativeStop) { return Err(ERROR.into()); }
        let guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard {
            return Err(ERROR.into());
        }
        checked_read(&dir(&require_unreleased_pair()?, slot)?, &Native(slot))
    }
    pub(crate) fn insert(slot: Slot, raw: &str) -> Result<(), String> {
        if matches!(slot, Slot::NativeStop) { return Err(ERROR.into()); }
        let mut guard = GATE.lock().map_err(|_| ERROR)?;
        if *guard {
            return Err(ERROR.into());
        }
        let path = dir(&require_unreleased_pair()?, slot)?;
        // A failed final directory sync can leave a visible but not durable marker.
        // Fence the process on any failed mutation until restart/reconciliation.
        let result = checked_insert(&path, &Native(slot), raw);
        if result.is_err() {
            *guard = true;
        }
        result
    }

}
#[cfg(target_os = "android")]
pub(crate) use android::{
    check_credential_rotation, check_registration_storage, completion, finish_reconciliation,
    native_stop_read, native_stop_insert, native_stop_delete, record_install_release, recover_install_release,
    initialize_authorized_pair, insert, needs_initialization, prepare_reconciliation, read, JournalBaseline,
};

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::cell::{Cell, RefCell};
    use std::sync::atomic::{AtomicU64, Ordering};
    struct Temp(std::path::PathBuf);
    impl Temp {
        fn new() -> Self {
            static N: AtomicU64 = AtomicU64::new(0);
            let path = std::env::temp_dir().join(format!(
                "arena-journal-{}-{}",
                std::process::id(),
                N.fetch_add(1, Ordering::Relaxed)
            ));
            use std::os::unix::fs::DirBuilderExt;
            fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            set_state(&path, State::Empty).unwrap();
            Self(path)
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    #[derive(Default)]
    struct Fake {
        value: RefCell<Option<String>>,
        fail: Cell<bool>,
    }
    impl Store for Fake {
        fn read(&self) -> Result<Option<String>, String> {
            Ok(self.value.borrow().clone())
        }
        fn insert(&self, raw: &str) -> Result<(), String> {
            *self.value.borrow_mut() = Some(raw.into());
            if self.fail.get() {
                Err(ERROR.into())
            } else {
                Ok(())
            }
        }
        fn delete(&self, _: &str) -> Result<(), String> {
            *self.value.borrow_mut() = None;
            if self.fail.get() {
                Err(ERROR.into())
            } else {
                Ok(())
            }
        }
    }
    #[test]
    fn update_release_recovers_after_each_partial_delete() {
        for boundary in ["before_delete", "hold_deleted", "install_deleted", "empty_stage", "both_empty"] {
            let root = Temp::new();
            let hold_dir = Temp::new();
            let install_dir = Temp::new();
            let hold = Fake::default();
            let install = Fake::default();
            checked_insert(&hold_dir.0, &hold, "hold-record").unwrap();
            checked_insert(&install_dir.0, &install, "install-record").unwrap();
            let binding = release_binding("pair", "hold-record", "install-record", InstallOutcome::Cancelled);
            write_pair_record(&root.0.join(RELEASE_INTENT), &binding).unwrap();
            if matches!(boundary, "hold_deleted" | "install_deleted" | "empty_stage" | "both_empty") {
                hold.delete("hold-record").unwrap();
            }
            if matches!(boundary, "install_deleted" | "both_empty") {
                install.delete("install-record").unwrap();
            }
            if boundary == "empty_stage" {
                write_pair_record(&hold_dir.0.join("state.stage"), "").unwrap();
            }
            if boundary == "both_empty" {
                set_state(&hold_dir.0, State::Empty).unwrap();
                set_state(&install_dir.0, State::Empty).unwrap();
            }
            let result = finish_release_intent(&root.0, "pair", &hold_dir.0, &install_dir.0, &hold, &install).unwrap();
            assert_eq!(result.map(InstallOutcome::label), Some("installation_cancelled"), "{boundary}");
            assert_eq!(checked_read(&hold_dir.0, &hold).unwrap(), None);
            assert_eq!(checked_read(&install_dir.0, &install).unwrap(), None);
            assert!(!release_in_progress(&root.0).unwrap());
        }
    }

    #[test]
    fn update_release_refuses_a_newer_record_and_unpublished_proof() {
        let root = Temp::new();
        let hold_dir = Temp::new();
        let install_dir = Temp::new();
        let hold = Fake::default();
        let install = Fake::default();
        checked_insert(&hold_dir.0, &hold, "hold-record").unwrap();
        checked_insert(&install_dir.0, &install, "new-install-record").unwrap();
        let binding = release_binding("pair", "hold-record", "old-install-record", InstallOutcome::Installed);
        write_pair_record(&root.0.join(RELEASE_STAGE), &binding[..10]).unwrap();
        assert!(finish_release_intent(&root.0, "pair", &hold_dir.0, &install_dir.0, &hold, &install).unwrap().is_none());
        assert!(!release_in_progress(&root.0).unwrap());
        write_pair_record(&root.0.join(RELEASE_INTENT), &binding).unwrap();
        assert!(finish_release_intent(&root.0, "pair", &hold_dir.0, &install_dir.0, &hold, &install).is_err());
        assert_eq!(checked_read(&hold_dir.0, &hold).unwrap().as_deref(), Some("hold-record"));
        assert_eq!(checked_read(&install_dir.0, &install).unwrap().as_deref(), Some("new-install-record"));
    }

    #[test]
    fn receipt_delete_retry_and_new_report_protection() {
        use crate::android_native_stop_outbox::test_verified_stop;
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        let (raw, receipt) = test_verified_stop("a", "1");
        let (next, next_receipt) = test_verified_stop("c", "2");
        stop_insert(&d.0, &store, &raw).unwrap();
        assert_eq!(stop_compare_delete(&d.0, &store, &raw, &next_receipt), Err(StopWriteError::Conflict));
        stop_compare_delete(&d.0, &store, &raw, &receipt).unwrap();
        assert_eq!(stop_recovery_read(&d.0, &store), Ok(None));
        stop_compare_delete(&d.0, &store, &raw, &receipt).unwrap();
        assert_eq!(stop_insert(&d.0, &store, &raw), Err(StopWriteError::Conflict));
        stop_insert(&d.0, &store, &next).unwrap();
        assert_eq!(stop_compare_delete(&d.0, &store, &raw, &receipt), Err(StopWriteError::Conflict));
        assert_eq!(stop_read(&d.0, &store), Ok(next.clone()));
        stop_compare_delete(&d.0, &store, &next, &next_receipt).unwrap();
    }

    #[test]
    fn receipt_delete_recovers_after_vault_mutation_error() {
        use crate::android_native_stop_outbox::test_verified_stop;
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        let (raw, receipt) = test_verified_stop("a", "1");
        stop_insert(&d.0, &store, &raw).unwrap();
        store.fail.set(true);
        assert_eq!(stop_compare_delete(&d.0, &store, &raw, &receipt), Err(StopWriteError::Uncertain));
        assert_eq!(state(&d.0), Ok(State::Present));
        assert!(stop_intent(&d.0).unwrap().is_some());
        assert_eq!(stop_recovery_read(&d.0, &Fake::default()), Ok(None));
        assert_eq!(state(&d.0), Ok(State::Empty));
    }

    #[test]
    fn receipt_delete_recovers_pending_intent_with_fresh_receipt() {
        use crate::android_native_stop_outbox::test_verified_stop;
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        let (raw, receipt) = test_verified_stop("a", "1");
        let (_, fresh) = test_verified_stop("a", "2");
        stop_insert(&d.0, &store, &raw).unwrap();
        let binding = receipt.deletion_binding(&raw).unwrap();
        write_pair_record(&d.0.join(STOP_DELETE_INTENT), &binding).unwrap();
        sync_dir(&d.0).unwrap();
        assert_eq!(stop_recovery_read(&d.0, &store), Ok(Some(raw.clone())));
        stop_compare_delete(&d.0, &store, &raw, &fresh).unwrap();
        assert_eq!(stop_recovery_read(&d.0, &store), Ok(None));
    }

    #[test]
    fn receipt_delete_recovery_at_intent_and_empty_marker_stages() {
        use crate::android_native_stop_outbox::test_verified_stop;
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        let (raw, receipt) = test_verified_stop("a", "1");
        let (_, fresh) = test_verified_stop("a", "2");
        stop_insert(&d.0, &store, &raw).unwrap();
        let binding = receipt.deletion_binding(&raw).unwrap();
        write_pair_record(&d.0.join(STOP_DELETE_STAGE), &binding).unwrap();
        assert_eq!(stop_recovery_read(&d.0, &store), Ok(Some(raw.clone())));
        assert!(stop_insert(&d.0, &store, &raw).is_err());
        stop_compare_delete(&d.0, &store, &raw, &fresh).unwrap();
        // Recreate the boundary after vault delete but before E rename.
        set_state(&d.0, State::Present).unwrap();
        write_pair_record(&d.0.join("state.stage"), "E").unwrap();
        assert_eq!(stop_recovery_read(&d.0, &store), Ok(None));
        assert_eq!(state(&d.0), Ok(State::Empty));
        let corrupt = "0".repeat(STOP_BINDING_LEN);
        fs::remove_file(d.0.join(STOP_DELETE_INTENT)).unwrap();
        write_pair_record(&d.0.join(STOP_DELETE_INTENT), &corrupt).unwrap();
        assert!(stop_recovery_read(&d.0, &store).is_err());
    }

    #[test]
    fn receipt_delete_partial_intent_fails_closed() {
        use crate::android_native_stop_outbox::test_verified_stop;
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        let (raw, receipt) = test_verified_stop("a", "1");
        stop_insert(&d.0, &store, &raw).unwrap();
        write_pair_record(&d.0.join(STOP_DELETE_STAGE), "aa").unwrap();
        assert!(stop_recovery_read(&d.0, &store).is_err());
        assert_eq!(stop_compare_delete(&d.0, &store, &raw, &receipt), Err(StopWriteError::Uncertain));
        assert_eq!(store.read(), Ok(Some(raw)));
    }

    #[test]
    fn receipt_delete_missing_or_conflicting_evidence_blocks() {
        use crate::android_native_stop_outbox::test_verified_stop;
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        let (raw, receipt) = test_verified_stop("a", "1");
        let (other, _) = test_verified_stop("c", "2");
        stop_insert(&d.0, &store, &raw).unwrap();
        assert!(stop_recovery_read(&d.0, &Fake::default()).is_err());
        assert_eq!(stop_compare_delete(&d.0, &Fake::default(), &raw, &receipt), Err(StopWriteError::Uncertain));
        write_pair_record(&d.0.join(STOP_DELETE_INTENT), &receipt.deletion_binding(&raw).unwrap()).unwrap();
        *store.value.borrow_mut() = Some(other.clone());
        assert!(stop_recovery_read(&d.0, &store).is_err());
        assert_eq!(stop_compare_delete(&d.0, &store, &raw, &receipt), Err(StopWriteError::Conflict));
        assert_eq!(store.read(), Ok(Some(other)));
    }

    #[test]
    fn registration_rejects_pending_or_uncertain_stop() {
        let d = Temp::new();
        let store = Fake::default();
        let missing = d.0.join("missing");
        assert!(stop_registration_clear(&missing, &store).is_ok());
        *store.value.borrow_mut() = Some("orphan".into());
        assert!(stop_registration_clear(&missing, &store).is_err());
        *store.value.borrow_mut() = None;
        fs::remove_file(d.0.join("state.v1")).unwrap();
        assert!(stop_registration_clear(&d.0, &store).is_ok());
        stop_insert(&d.0, &store, "pending").unwrap();
        assert!(stop_registration_clear(&d.0, &store).is_err());
        *store.value.borrow_mut() = None;
        assert!(stop_registration_clear(&d.0, &store).is_err());
        set_state(&d.0, State::Uncertain).unwrap();
        assert!(stop_registration_clear(&d.0, &store).is_err());
    }
    #[test]
    fn recovery_distinguishes_never_written_from_uncertainty() {
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        assert_eq!(stop_recovery_read(&d.0, &store), Ok(None));
        *store.value.borrow_mut() = Some("orphan".into());
        assert!(stop_recovery_read(&d.0, &store).is_err());
        *store.value.borrow_mut() = None;
        set_state(&d.0, State::Uncertain).unwrap();
        assert!(stop_recovery_read(&d.0, &store).is_err());
    }
    #[test]
    fn native_stop_write_once_and_missing_ciphertext() {
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        assert!(checked_read(&d.0, &store).is_err());
        stop_insert(&d.0, &store, "synthetic-stop").unwrap();
        stop_insert(&d.0, &store, "synthetic-stop").unwrap();
        assert!(stop_insert(&d.0, &store, "different").is_err());
        assert_eq!(checked_read(&d.0, &store), Ok(Some("synthetic-stop".into())));
        assert_eq!(fs::read(d.0.join("state.v1")).unwrap(), b"P");
        *store.value.borrow_mut() = None;
        assert!(checked_read(&d.0, &store).is_err());
        assert!(stop_insert(&d.0, &store, "different").is_err());
    }

    #[test]
    fn native_stop_interrupted_commit_and_orphan_fail_closed() {
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        *store.value.borrow_mut() = Some("orphan".into());
        assert!(stop_insert(&d.0, &store, "new").is_err());
        *store.value.borrow_mut() = None;
        store.fail.set(true);
        assert!(stop_insert(&d.0, &store, "first").is_err());
        assert_eq!(state(&d.0), Ok(State::Uncertain));
        store.fail.set(false);
        assert!(checked_read(&d.0, &store).is_err());
        assert!(stop_insert(&d.0, &store, "first").is_err());
        assert_eq!(store.read(), Ok(Some("first".into())));
    }

    #[test]
    fn native_stop_locked_concurrent_conflict_and_retry() {
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let gate = Mutex::new(false);
        let store = Mutex::new(Fake::default());
        let barrier = std::sync::Barrier::new(2);
        let (a, b) = std::thread::scope(|scope| {
            let run = |raw: &str| {
                barrier.wait();
                stop_locked(&gate, || stop_insert(&d.0, &*store.lock().unwrap(), raw))
            };
            let a = scope.spawn(move || run("first"));
            let b = scope.spawn(move || run("second"));
            (a.join().unwrap(), b.join().unwrap())
        });
        let winner = if a.is_ok() {
            assert_eq!(b, Err(StopWriteError::Conflict)); "first"
        } else {
            assert_eq!(a, Err(StopWriteError::Conflict)); assert!(b.is_ok()); "second"
        };
        assert!(!*gate.lock().unwrap());
        assert_eq!(stop_read(&d.0, &*store.lock().unwrap()).unwrap(), winner);
        assert!(stop_locked(&gate, || stop_insert(&d.0, &*store.lock().unwrap(), winner)).is_ok());
    }
    #[test]
    fn native_stop_empty_and_uncertainty_are_blocked() {
        let d = Temp::new();
        let store = Fake::default();
        assert!(stop_read(&d.0, &store).is_err());
        let gate = Mutex::new(false);
        assert_eq!(stop_locked(&gate, || stop_insert(&d.0, &store, "first")), Err(StopWriteError::Uncertain));
        assert!(*gate.lock().unwrap());
        assert_eq!(stop_locked(&gate, || panic!("fenced")), Err(StopWriteError::Uncertain));
    }
    // File-backed synthetic vault: exercises actual process death and durable
    // markers, not Android Keystore cryptography or SharedPreferences internals.
    struct CrashStore<'a> { root: &'a Path, boundary: &'a str }
    impl Store for CrashStore<'_> {
        fn read(&self) -> Result<Option<String>, String> {
            match fs::read_to_string(self.root.join("fake-vault")) {
                Ok(raw) => Ok(Some(raw)),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
                Err(_) => Err(ERROR.into()),
            }
        }
        fn insert(&self, raw: &str) -> Result<(), String> {
            if self.boundary == "before-vault" { std::process::exit(73); }
            let mut f = OpenOptions::new().create_new(true).write(true).mode(0o600)
                .open(self.root.join("fake-vault")).map_err(|_| ERROR)?;
            f.write_all(raw.as_bytes()).map_err(|_| ERROR)?;
            f.sync_all().map_err(|_| ERROR)?;
            sync_dir(self.root)?;
            if self.boundary == "after-vault" { std::process::exit(73); }
            Ok(())
        }
        fn delete(&self, expected: &str) -> Result<(), String> {
            if self.read()?.as_deref() != Some(expected) { return Err(ERROR.into()); }
            if self.boundary == "before-delete" { std::process::exit(74); }
            fs::remove_file(self.root.join("fake-vault")).map_err(|_| ERROR)?;
            sync_dir(self.root)?;
            if self.boundary == "after-delete" { std::process::exit(74); }
            Ok(())
        }
    }
    pub(crate) async fn check_http_receipt_drain<F>(
        raw: String,
        receive: impl FnOnce(String) -> F,
    )
    where
        F: std::future::Future<Output = crate::android_native_stop_outbox::VerifiedStopReceipt>,
    {
        use crate::android_native_stop_outbox::test_verified_stop;

        let dir = Temp::new();
        fs::remove_file(dir.0.join("state.v1")).unwrap();
        let store = CrashStore { root: &dir.0, boundary: "" };
        stop_insert(&dir.0, &store, &raw).unwrap();

        let stored = stop_recovery_read(&dir.0, &store).unwrap().unwrap();
        let receipt = receive(stored).await;
        assert_eq!(stop_recovery_read(&dir.0, &store), Ok(Some(raw.clone())));
        stop_compare_delete(&dir.0, &store, &raw, &receipt).unwrap();
        assert_eq!(stop_recovery_read(&dir.0, &store), Ok(None));
        assert_eq!(state(&dir.0), Ok(State::Empty));

        let (next, _) = test_verified_stop("c", "3");
        stop_insert(&dir.0, &store, &next).unwrap();
        assert_eq!(
            stop_compare_delete(&dir.0, &store, &raw, &receipt),
            Err(StopWriteError::Conflict),
        );
        assert_eq!(stop_recovery_read(&dir.0, &store), Ok(Some(next)));
    }

    #[test]
    fn receipt_delete_crash_child() {
        let Some(root) = std::env::var_os("ARENA_STOP_DELETE_CHILD") else { return; };
        let root = std::path::PathBuf::from(root);
        let boundary = std::env::var("ARENA_STOP_DELETE_BOUNDARY").unwrap();
        let store = CrashStore { root: &root, boundary: &boundary };
        let (raw, receipt) = crate::android_native_stop_outbox::test_verified_stop("a", "1");
        stop_compare_delete(&root, &store, &raw, &receipt).unwrap();
        std::process::exit(74);
    }

    #[test]
    fn receipt_delete_real_process_restart() {
        for boundary in ["before-delete", "after-delete", "committed"] {
            let d = Temp::new();
            fs::remove_file(d.0.join("state.v1")).unwrap();
            let store = CrashStore { root: &d.0, boundary: "" };
            let (raw, receipt) = crate::android_native_stop_outbox::test_verified_stop("a", "1");
            stop_insert(&d.0, &store, &raw).unwrap();
            let name = format!("{}::receipt_delete_crash_child",
                module_path!().split_once("::").unwrap().1);
            let status = std::process::Command::new(std::env::current_exe().unwrap())
                .args(["--exact", &name])
                .env("ARENA_STOP_DELETE_CHILD", &d.0)
                .env("ARENA_STOP_DELETE_BOUNDARY", boundary)
                .output().unwrap().status;
            assert_eq!(status.code(), Some(74));
            if boundary == "before-delete" {
                assert_eq!(stop_recovery_read(&d.0, &store), Ok(Some(raw.clone())));
                let (_, fresh) = crate::android_native_stop_outbox::test_verified_stop("a", "2");
                stop_compare_delete(&d.0, &store, &raw, &fresh).unwrap();
            }
            assert_eq!(stop_recovery_read(&d.0, &store), Ok(None));
            assert_eq!(state(&d.0), Ok(State::Empty));
            let (next, _) = crate::android_native_stop_outbox::test_verified_stop("c", "3");
            stop_insert(&d.0, &store, &next).unwrap();
            assert_eq!(stop_compare_delete(&d.0, &store, &raw, &receipt), Err(StopWriteError::Conflict));
            assert_eq!(stop_read(&d.0, &store), Ok(next));
        }
    }

    #[test]
    fn receipt_delete_concurrent_retry_cannot_delete_next_report() {
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Mutex::new(Fake::default());
        let gate = Mutex::new(false);
        let (raw, receipt) = crate::android_native_stop_outbox::test_verified_stop("a", "1");
        let (next, _) = crate::android_native_stop_outbox::test_verified_stop("c", "2");
        stop_insert(&d.0, &*store.lock().unwrap(), &raw).unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::scope(|scope| {
            let first = scope.spawn(|| {
                stop_locked(&gate, || stop_compare_delete(&d.0, &*store.lock().unwrap(), &raw, &receipt)).unwrap();
                stop_locked(&gate, || stop_insert(&d.0, &*store.lock().unwrap(), &next)).unwrap();
                tx.send(()).unwrap();
            });
            let (gate_ref, store_ref, path, raw_ref, receipt_ref) = (&gate, &store, &d.0, &raw, &receipt);
            let retry = scope.spawn(move || {
                rx.recv().unwrap();
                assert_eq!(stop_locked(gate_ref, || stop_compare_delete(path, &*store_ref.lock().unwrap(), raw_ref, receipt_ref)), Err(StopWriteError::Conflict));
            });
            first.join().unwrap();
            retry.join().unwrap();
        });
        assert_eq!(stop_locked(&gate, || stop_compare_delete(&d.0, &*store.lock().unwrap(), &raw, &receipt)), Err(StopWriteError::Conflict));
        assert_eq!(stop_read(&d.0, &*store.lock().unwrap()), Ok(next));
        assert!(!*gate.lock().unwrap());
    }

    #[test]
    fn native_stop_crash_child() {
        let Some(root) = std::env::var_os("ARENA_STOP_JOURNAL_CHILD") else { return; };
        let root = std::path::PathBuf::from(root);
        let boundary = std::env::var("ARENA_STOP_JOURNAL_BOUNDARY").unwrap();
        let store = CrashStore { root: &root, boundary: &boundary };
        stop_insert(&root, &store, "synthetic-only").unwrap();
        std::process::exit(73);
    }
    #[test]
    fn native_stop_process_exit_at_vault_boundaries() {
        for boundary in ["before-vault", "after-vault", "committed"] {
            let d = Temp::new();
            fs::remove_file(d.0.join("state.v1")).unwrap();
            let name = format!("{}::native_stop_crash_child",
                module_path!().split_once("::").unwrap().1);
            let status = std::process::Command::new(std::env::current_exe().unwrap())
                .args(["--exact", &name])
                .env("ARENA_STOP_JOURNAL_CHILD", &d.0)
                .env("ARENA_STOP_JOURNAL_BOUNDARY", boundary)
                .output().unwrap().status;
            assert_eq!(status.code(), Some(73));
            let store = CrashStore { root: &d.0, boundary: "" };
            if boundary == "committed" {
                assert_eq!(checked_read(&d.0, &store), Ok(Some("synthetic-only".into())));
                stop_insert(&d.0, &store, "synthetic-only").unwrap();
            } else {
                assert_eq!(state(&d.0), Ok(State::Uncertain));
                assert!(checked_read(&d.0, &store).is_err());
                assert!(stop_insert(&d.0, &store, "synthetic-only").is_err());
            }
            assert!(stop_insert(&d.0, &store, "other").is_err());
        }
    }
    #[test]
    fn native_stop_partial_marker_blocks_even_with_vault_value() {
        let d = Temp::new();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        let store = Fake::default();
        stop_insert(&d.0, &store, "synthetic").unwrap();
        OpenOptions::new().write(true).create_new(true).mode(0o600)
            .open(d.0.join("state.stage")).unwrap().sync_all().unwrap();
        assert!(checked_read(&d.0, &store).is_err());
        assert!(stop_insert(&d.0, &store, "synthetic").is_err());
    }

    const IDENTITY: &str = concat!("0123456789abcdef0123456789abcdef",
        "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef");
    const PROVEN: BaselineEvidence = BaselineEvidence {
        authenticated_idle: true, installer_reconciled: true, identity_bound: true,
    };

    fn empty_paths(root: &Temp) -> (std::path::PathBuf, std::path::PathBuf) {
        use std::os::unix::fs::DirBuilderExt;
        let hold = root.0.join("hold");
        let install = root.0.join("install");
        fs::DirBuilder::new().mode(0o700).create(&hold).unwrap();
        fs::DirBuilder::new().mode(0o700).create(&install).unwrap();
        (hold, install)
    }

    #[test]
    fn new_token_can_be_registered_after_delete_when_journals_are_empty() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);
        let (hs, is) = (Fake::default(), Fake::default());
        let clear = |hs: &Fake, is: &Fake| registration_slots_clear(&root.0, &hold, &install, hs, is);
        clear(&hs, &is).unwrap();
        initialize_pair(&root.0, &hold, &install, &hs, &is, IDENTITY, PROVEN).unwrap();
        // A committed pair with two empty slots holds nothing a new token could orphan.
        clear(&hs, &is).unwrap();
        checked_insert(&hold, &hs, "held").unwrap();
        assert!(clear(&hs, &is).is_err());
        checked_delete(&hold, &hs, "held").unwrap();
        clear(&hs, &is).unwrap();
        write_pair_record(&root.0.join(PAIR_INTENT), &format!("{IDENTITY}{}", "a".repeat(64))).unwrap();
        assert!(clear(&hs, &is).is_err());
    }

    #[test]
    fn pair_requires_all_evidence_then_commits_both_and_retries_same_identity() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);
        let hs = Fake::default();
        let is = Fake::default();
        for bits in 0..7 {
            let evidence = BaselineEvidence {
                authenticated_idle: bits & 1 != 0,
                installer_reconciled: bits & 2 != 0,
                identity_bound: bits & 4 != 0,
            };
            assert!(initialize_pair(&root.0, &hold, &install, &hs, &is, IDENTITY, evidence).is_err());
            assert_eq!(state(&hold), Ok(State::Uninitialized));
            assert_eq!(state(&install), Ok(State::Uninitialized));
            assert_eq!(pair_id(&root.0), Ok(None));
        }
        for _ in 0..2 {
            initialize_pair(&root.0, &hold, &install, &hs, &is, IDENTITY, PROVEN).unwrap();
            assert_eq!(pair_id(&root.0), Ok(Some(IDENTITY.into())));
            assert_eq!(checked_read(&hold, &hs), Ok(None));
            assert_eq!(checked_read(&install, &is), Ok(None));
        }
        assert!(initialize_pair(&root.0, &hold, &install, &hs, &is, &"a".repeat(PAIR_ID_LEN), PROVEN).is_err());
    }

    #[test]
    fn partially_staged_pair_stays_blocked_after_reopen() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);
        OpenOptions::new().write(true).create_new(true).mode(0o600)
            .open(root.0.join(PAIR_STAGE)).unwrap().write_all(IDENTITY.as_bytes()).unwrap();
        set_state(&hold, State::Empty).unwrap();
        assert!(pair_id(&root.0).is_err());
        assert!(initialize_pair(
            &root.0, &hold, &install, &Fake::default(), &Fake::default(), IDENTITY, PROVEN,
        ).is_err());
        assert_eq!(state(&install), Ok(State::Uninitialized));
    }

    #[test]
    fn authorized_restart_finishes_only_the_same_partial_pair() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);
        write_pair_record(&root.0.join(PAIR_INTENT), &format!("{IDENTITY}{}", "a".repeat(64))).unwrap();
        write_pair_record(&root.0.join(PAIR_STAGE), IDENTITY).unwrap();
        set_state(&hold, State::Empty).unwrap();
        let holds = Fake::default();
        let installs = Fake::default();
        assert!(pair_id(&root.0).is_err());
        assert!(initialize_pair(
            &root.0, &hold, &install, &holds, &installs, &"b".repeat(PAIR_ID_LEN), PROVEN,
        ).is_err());
        *installs.value.borrow_mut() = Some("unresolved".into());
        assert!(initialize_pair(&root.0, &hold, &install, &holds, &installs, IDENTITY, PROVEN).is_err());
        *installs.value.borrow_mut() = None;
        initialize_pair(&root.0, &hold, &install, &holds, &installs, IDENTITY, PROVEN).unwrap();
        assert_eq!(pair_id(&root.0), Ok(Some(IDENTITY.into())));
        assert!(read_intent(&root.0).unwrap().is_some());
    }

    #[test]
    fn intent_from_older_app_version_moves_to_current_version_with_same_nonce() {
        let root = Temp::new();
        let (nonce, marker) = IDENTITY.split_at(NONCE_LEN);
        let old = format!("{IDENTITY}{}", "a".repeat(64));
        write_pair_record(&root.0.join(PAIR_INTENT), &old).unwrap();
        assert_eq!(reconcile_intent(&root.0, &old, marker, &"a".repeat(64)), Ok(false));
        assert_eq!(read_intent(&root.0).unwrap(), Some(old.clone()));
        assert_eq!(reconcile_intent(&root.0, &old, marker, &"b".repeat(64)), Ok(true));
        let moved = read_intent(&root.0).unwrap().unwrap();
        assert_eq!(moved, format!("{nonce}{marker}{}", "b".repeat(64)));
        assert!(!root.0.join(PAIR_INTENT_NEXT).exists());
        // A leftover temporary file from an interrupted move is replaced.
        write_pair_record(&root.0.join(PAIR_INTENT_NEXT), "partial").unwrap();
        assert_eq!(reconcile_intent(&root.0, &moved, marker, &"c".repeat(64)), Ok(true));
        assert!(read_intent(&root.0).unwrap().unwrap().ends_with(&"c".repeat(64)));
    }

    #[test]
    fn intent_for_other_token_or_partial_pair_stays_blocked() {
        let root = Temp::new();
        let marker = &IDENTITY[NONCE_LEN..];
        let old = format!("{IDENTITY}{}", "a".repeat(64));
        write_pair_record(&root.0.join(PAIR_INTENT), &old).unwrap();
        let other = "f".repeat(PAIR_ID_LEN - NONCE_LEN);
        assert!(reconcile_intent(&root.0, &old, &other, &"a".repeat(64)).unwrap_err().contains("innego tokenu"));
        write_pair_record(&root.0.join(PAIR_STAGE), IDENTITY).unwrap();
        assert!(reconcile_intent(&root.0, &old, marker, &"b".repeat(64)).unwrap_err().contains("częściowo"));
        assert_eq!(read_intent(&root.0).unwrap(), Some(old.clone()));
        fs::remove_file(root.0.join(PAIR_STAGE)).unwrap();
        write_pair_record(&root.0.join(PAIR_MARKER), IDENTITY).unwrap();
        assert!(reconcile_intent(&root.0, &old, marker, &"b".repeat(64)).is_err());
        assert_eq!(read_intent(&root.0).unwrap(), Some(old));
    }

    #[test]
    fn committed_pair_stays_unavailable_until_completion_is_acknowledged() {
        let root = Temp::new();
        write_pair_record(&root.0.join(PAIR_MARKER), IDENTITY).unwrap();
        let intent = root.0.join(PAIR_INTENT);
        write_pair_record(&intent, &format!("{IDENTITY}{}", "a".repeat(64))).unwrap();
        assert!(available_pair(&root.0).is_err());
        fs::remove_file(&intent).unwrap();
        sync_dir(&root.0).unwrap();
        assert_eq!(available_pair(&root.0), Ok(IDENTITY.into()));
        write_pair_record(&intent, "partial").unwrap();
        assert!(available_pair(&root.0).is_err());
    }

    #[test]
    fn pair_does_not_adopt_existing_slot_or_secret() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);
        let hs = Fake::default();
        let is = Fake::default();
        *is.value.borrow_mut() = Some("existing record".into());
        assert!(initialize_pair(&root.0, &hold, &install, &hs, &is, IDENTITY, PROVEN).is_err());
        assert_eq!(is.read(), Ok(Some("existing record".into())));
        *is.value.borrow_mut() = None;
        set_state(&hold, State::Empty).unwrap();
        assert!(initialize_pair(&root.0, &hold, &install, &hs, &is, IDENTITY, PROVEN).is_err());
        assert_eq!(pair_id(&root.0), Ok(None));
    }

    #[test]
    fn interrupted_marker_rename_leaves_both_slots_unavailable() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);

        struct InterruptRename<'a>(&'a Path);
        impl Store for InterruptRename<'_> {
            fn read(&self) -> Result<Option<String>, String> {
                // Once the stage exists, force rename to fail after the slot
                // files have been synced. The namespace has no commit marker.
                if self.0.join(PAIR_STAGE).exists() {
                    fs::create_dir(self.0.join(PAIR_MARKER))
                        .or_else(|err| if err.kind() == std::io::ErrorKind::AlreadyExists {
                            Ok(())
                        } else { Err(err) })
                        .map_err(|_| ERROR)?;
                }
                Ok(None)
            }

            fn insert(&self, _: &str) -> Result<(), String> { Err(ERROR.into()) }
            fn delete(&self, _: &str) -> Result<(), String> { Err(ERROR.into()) }
        }

        assert!(initialize_pair(
            &root.0, &hold, &install, &Fake::default(), &InterruptRename(&root.0),
            IDENTITY, PROVEN,
        ).is_err());
        assert_eq!(state(&hold), Ok(State::Empty));
        assert_eq!(state(&install), Ok(State::Empty));
        assert!(pair_id(&root.0).is_err());
        assert!(initialize_pair(
            &root.0, &hold, &install, &Fake::default(), &Fake::default(), IDENTITY, PROVEN,
        ).is_err());
    }

    #[test]
    fn first_root_fsync_failure_keeps_pair_staged_and_both_slots_blocked() {
        let root = Temp::new();
        let (hold, install) = empty_paths(&root);
        assert!(initialize_pair_with_sync(
            &root.0, &hold, &install, &Fake::default(), &Fake::default(),
            IDENTITY, PROVEN, |_| Err(ERROR.into()),
        ).is_err());
        assert_eq!(state(&hold), Ok(State::Uninitialized));
        assert_eq!(state(&install), Ok(State::Uninitialized));
        assert!(pair_id(&root.0).is_err());
    }

    #[test]
    fn roundtrip_and_conflict() {
        let d = Temp::new();
        let s = Fake::default();
        assert_eq!(checked_read(&d.0, &s), Ok(None));
        checked_insert(&d.0, &s, "synthetic").unwrap();
        assert!(checked_insert(&d.0, &s, "different").is_err());
        assert!(checked_delete(&d.0, &s, "different").is_err());
        assert_eq!(checked_read(&d.0, &s), Ok(Some("synthetic".into())));
        checked_delete(&d.0, &s, "synthetic").unwrap();
        assert_eq!(checked_read(&d.0, &s), Ok(None));
    }
    #[test]
    fn failed_insert_survives_new_store_instance() {
        let d = Temp::new();
        let s = Fake::default();
        s.fail.set(true);
        assert!(checked_insert(&d.0, &s, "synthetic").is_err());
        assert_eq!(state(&d.0), Ok(State::Uncertain));
        let restarted = Fake::default();
        assert!(checked_read(&d.0, &restarted).is_err());
    }
    #[test]
    fn failed_delete_and_missing_present_block() {
        let d = Temp::new();
        let s = Fake::default();
        checked_insert(&d.0, &s, "synthetic").unwrap();
        assert!(checked_read(&d.0, &Fake::default()).is_err());
        s.fail.set(true);
        assert!(checked_delete(&d.0, &s, "synthetic").is_err());
        assert!(checked_read(&d.0, &Fake::default()).is_err());
    }
    #[test]
    fn unexpected_record_and_partial_stage_block() {
        let d = Temp::new();
        let s = Fake::default();
        *s.value.borrow_mut() = Some("unexpected".into());
        assert!(checked_read(&d.0, &s).is_err());
        fs::write(d.0.join("state.stage"), b"partial").unwrap();
        assert!(checked_read(&d.0, &Fake::default()).is_err());
    }

    #[test]
    fn missing_marker_never_implies_no_legacy_hold() {
        let d = Temp::new();
        let s = Fake::default();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        assert_eq!(state(&d.0), Ok(State::Uninitialized));
        assert!(checked_read(&d.0, &s).is_err());
        assert!(checked_insert(&d.0, &s, "synthetic").is_err());
        assert!(s.value.borrow().is_none());
    }
    #[test]
    fn crash_boundaries_remain_blocked() {
        let d = Temp::new();
        let s = Fake::default();
        set_state(&d.0, State::Uncertain).unwrap();
        assert!(checked_read(&d.0, &s).is_err()); // before vault mutation
        s.insert("synthetic").unwrap();
        assert!(checked_read(&d.0, &s).is_err()); // after mutation, before marker
        set_state(&d.0, State::Present).unwrap();
        assert_eq!(checked_read(&d.0, &s), Ok(Some("synthetic".into())));
        set_state(&d.0, State::Uncertain).unwrap();
        s.delete("synthetic").unwrap();
        assert!(checked_read(&d.0, &s).is_err()); // after delete, before commit
    }

    #[test]
    fn baseline_requires_all_independent_evidence() {
        let d = Temp::new();
        let s = Fake::default();
        fs::remove_file(d.0.join("state.v1")).unwrap();
        for mask in 0..7 {
            let e = BaselineEvidence {
                authenticated_idle: mask & 1 != 0,
                installer_reconciled: mask & 2 != 0,
                identity_bound: mask & 4 != 0,
            };
            assert!(initialize_empty(&d.0, &s, e).is_err());
            assert_eq!(state(&d.0), Ok(State::Uninitialized));
        }
        let e = BaselineEvidence {
            authenticated_idle: true,
            installer_reconciled: true,
            identity_bound: true,
        };
        initialize_empty(&d.0, &s, e).unwrap();
        initialize_empty(&d.0, &s, e).unwrap();
        assert_eq!(checked_read(&d.0, &s), Ok(None));
    }
    #[test]
    fn baseline_never_clears_uncertain_or_existing_records() {
        let d = Temp::new();
        let s = Fake::default();
        let e = BaselineEvidence {
            authenticated_idle: true,
            installer_reconciled: true,
            identity_bound: true,
        };
        fs::remove_file(d.0.join("state.v1")).unwrap();
        s.insert("synthetic").unwrap();
        assert!(initialize_empty(&d.0, &s, e).is_err());
        assert_eq!(s.read().unwrap().as_deref(), Some("synthetic"));
        set_state(&d.0, State::Uncertain).unwrap();
        assert!(initialize_empty(&d.0, &s, e).is_err());
        assert_eq!(state(&d.0), Ok(State::Uncertain));
        set_state(&d.0, State::Present).unwrap();
        assert!(initialize_empty(&d.0, &s, e).is_err());
    }
}
