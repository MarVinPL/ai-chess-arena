//! Removal of a cached model ordered from the panel.
//!
//! The WebView never names a file: it passes back the id of the command, and
//! only the digest the Arena sent with that command can be removed, once.
use std::path::Path;
use std::sync::Mutex;

/// (command id, SHA-256) of the last removal the authenticated poll delivered.
static ORDERED: Mutex<Option<(String, String)>> = Mutex::new(None);

/// Called with every sanitized poll answer that carries a command.
pub(crate) fn remember(command: &serde_json::Value) {
    if command["kind"] != "remove" {
        return;
    }
    if let (Some(id), Some(digest)) = (command["command_id"].as_str(), command["sha256"].as_str()) {
        *ORDERED.lock().unwrap_or_else(|e| e.into_inner()) = Some((id.to_owned(), digest.to_owned()));
    }
}

fn take(command_id: &str) -> Option<String> {
    let mut ordered = ORDERED.lock().unwrap_or_else(|e| e.into_inner());
    if ordered.as_ref().is_some_and(|(id, _)| id == command_id) {
        ordered.take().map(|(_, digest)| digest)
    } else {
        None
    }
}

/// Refused while a model is loaded (the cache's exclusive gate).
pub(crate) fn remove_ordered(root: &Path, command_id: &str) -> Result<bool, String> {
    let digest = take(command_id).ok_or("Brak polecenia usunięcia z Areny")?;
    crate::android_model_cache::retire_model(root, &digest, false, false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_ordered_digest_can_be_taken_and_only_once() {
        let digest = "ab".repeat(32);
        remember(&serde_json::json!({"kind": "start", "command_id": "a"}));
        assert_eq!(take("a"), None);
        remember(&serde_json::json!({"kind": "remove", "command_id": "b", "sha256": digest}));
        assert_eq!(take("c"), None);
        assert_eq!(take("b"), Some(digest));
        assert_eq!(take("b"), None);
    }
}
