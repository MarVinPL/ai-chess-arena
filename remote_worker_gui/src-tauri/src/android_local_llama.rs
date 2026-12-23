//! Experimental on-device inference adapter for an existing llama.cpp server
//! running on THIS Android phone (e.g. Termux). It is never an Arena/VPS
//! inference service. The address is fixed to loopback and cannot be changed
//! by webview input or remote jobs.
//!
//! Important: a llama-server --alias equal to model SHA-256 is a routing
//! check, NOT cryptographic verification of actual GGUF bytes. Production
//! acceptance still needs an app-owned verified model/runtime.
use std::sync::atomic::{AtomicBool, Ordering};
#[cfg(target_os = "android")]
use std::time::Duration;

use serde_json::Value;
#[cfg(target_os = "android")]
use serde_json::json;

#[cfg(target_os = "android")]
const LOCAL_SERVER: &str = "http://127.0.0.1:8088";
static GENERATION_ACTIVE: AtomicBool = AtomicBool::new(false);
#[cfg(any(target_os = "android", test))]
static NATIVE_CLEANUP_UNCERTAIN: AtomicBool = AtomicBool::new(false);
#[cfg(any(target_os = "android", test))]
static LOCAL_OPERATION_ACTIVE: AtomicBool = AtomicBool::new(false);
// #979: what holds the permit, so that a refusal can say it.
#[cfg(any(target_os = "android", test))]
static LOCAL_OPERATION_NAME: std::sync::Mutex<Option<&'static str>> = std::sync::Mutex::new(None);

#[cfg(any(target_os = "android", test))]
fn set_operation_name(name: Option<&'static str>) {
    *LOCAL_OPERATION_NAME.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = name;
}

#[cfg(any(target_os = "android", test))]
pub(crate) struct LocalOperationPermit;

#[cfg(any(target_os = "android", test))]
impl LocalOperationPermit {
    pub(crate) fn name(&self, name: &'static str) {
        set_operation_name(Some(name));
    }
}

#[cfg(any(target_os = "android", test))]
impl Drop for LocalOperationPermit {
    fn drop(&mut self) {
        set_operation_name(None);
        LOCAL_OPERATION_ACTIVE.store(false, Ordering::SeqCst);
    }
}

#[cfg(any(target_os = "android", test))]
pub(crate) fn acquire_local_operation() -> Result<LocalOperationPermit, String> {
    let permit = acquire_operation_inner()?;
    #[cfg(target_os = "android")]
    crate::android_supervisor_handoff::require_clear()?;
    Ok(permit)
}

#[cfg(any(target_os = "android", test))]
fn acquire_operation_inner() -> Result<LocalOperationPermit, String> {
    LOCAL_OPERATION_ACTIVE
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .map_err(|_| match *LOCAL_OPERATION_NAME.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) {
            Some(name) => format!("Teraz trwa: {name}. Poczekaj na koniec albo to zatrzymaj i spróbuj ponownie"),
            None => "Inna lokalna operacja Workera jest w toku".to_owned(),
        })?;
    let permit = LocalOperationPermit;
    if NATIVE_CLEANUP_UNCERTAIN.load(Ordering::Acquire) {
        return Err("Niepotwierdzony cleanup silnika natywnego".into());
    }
    Ok(permit)
}

#[cfg(any(target_os = "android", test))]
pub(crate) struct LocalGenerationPermit {
    _operation: LocalOperationPermit,
}

#[cfg(any(target_os = "android", test))]
impl LocalGenerationPermit {
    pub(crate) fn name(&self, name: &'static str) {
        self._operation.name(name);
    }

    // When the controlled dispatcher selects v1-v3, preserve the legacy
    // generation diagnostic without releasing the common operation permit.
    pub(crate) fn mark_legacy_generation(&mut self) {
        GENERATION_ACTIVE.store(true, Ordering::SeqCst);
    }
}

#[cfg(any(target_os = "android", test))]
impl Drop for LocalGenerationPermit {
    fn drop(&mut self) {
        GENERATION_ACTIVE.store(false, Ordering::SeqCst);
    }
}

#[cfg(any(target_os = "android", test))]
pub(crate) fn acquire_generation() -> Result<LocalGenerationPermit, String> {
    let operation = acquire_local_operation()?;
    operation.name("liczenie ruchu");
    GENERATION_ACTIVE.store(true, Ordering::SeqCst);
    Ok(LocalGenerationPermit { _operation: operation })
}

#[cfg(target_os = "android")]
pub(crate) fn fence_uncertain_native_cleanup() {
    NATIVE_CLEANUP_UNCERTAIN.store(true, Ordering::Release);
}

#[cfg(target_os = "android")]
pub(crate) fn acquire_supervisor_recovery() -> Result<LocalGenerationPermit, String> {
    Ok(LocalGenerationPermit { _operation: acquire_operation_inner()? })
}

#[cfg(any(target_os = "android", test))]
pub(crate) fn acquire_native_generation() -> Result<LocalGenerationPermit, String> {
    let permit = LocalGenerationPermit { _operation: acquire_local_operation()? };
    permit.name("liczenie ruchu");
    Ok(permit)
}

pub(crate) fn generation_active() -> bool {
    GENERATION_ACTIVE.load(Ordering::SeqCst)
}

pub(crate) fn valid_hex_sha256(digest: &str) -> bool {
    digest.len() == 64
        && digest.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub(crate) fn model_alias_matches(models: &Value, expected: &str) -> bool {
    if !valid_hex_sha256(expected) {
        return false;
    }
    let Some(data) = models.get("data").and_then(Value::as_array) else {
        return false;
    };
    // A single-server GGUF model must unambiguously advertise its SHA alias.
    data.len() == 1 && data[0].get("id").and_then(Value::as_str)
        .is_some_and(|id| id == expected || id == format!("sha256:{expected}"))
}

/// Advertise local readiness only if one llama.cpp model has a strict SHA
/// alias. The alias is not a cryptographic hash attestation of GGUF bytes.
#[cfg(target_os = "android")]
pub(crate) async fn probe_local_model_alias() -> Result<String, String> {
    inspect_model_alias().await.map_err(|(message, _)| message.to_owned())
}

// The diagnostic and readiness probe share a bounded, loopback-only reader.
#[cfg(target_os = "android")]
async fn inspect_model_alias() -> Result<String, (&'static str, &'static str)> {
    let client = crate::tls::client_builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(5))
        .build().map_err(|_| ("Brak klienta lokalnego modelu", "unavailable"))?;
    let mut response = client.get(format!("{LOCAL_SERVER}/v1/models"))
        .send().await.map_err(|_| ("Uruchom llama.cpp na telefonie (127.0.0.1:8088)", "unavailable"))?;
    if !response.status().is_success() {
        return Err(("Lokalny model na telefonie nie jest dostępny", "unavailable"));
    }
    const LIMIT: usize = 64 * 1024;
    if response.content_length().is_some_and(|n| n > LIMIT as u64) {
        return Err(("Zbyt duża lista modeli llama.cpp", "incompatible"));
    }
    let mut body = Vec::new();
    while let Some(chunk) = response.chunk().await
        .map_err(|_| ("Nie można odczytać modelu telefonu", "unavailable"))? {
        if chunk.len() > LIMIT - body.len() {
            return Err(("Zbyt duża lista modeli llama.cpp", "incompatible"));
        }
        body.extend_from_slice(&chunk);
    }
    parse_model_alias(&body).map_err(|message| (message, "incompatible"))
}

#[cfg(any(target_os = "android", test))]
fn parse_model_alias(body: &[u8]) -> Result<String, &'static str> {
    let models: Value = serde_json::from_slice(body)
        .map_err(|_| "Nieprawidłowa lista modeli llama.cpp")?;
    let items = models.get("data").and_then(Value::as_array)
        .ok_or("Lokalny serwer nie podał listy modeli")?;
    if items.len() != 1 {
        return Err("Wymagany dokładnie jeden lokalnie uruchomiony model");
    }
    let id = items[0].get("id").and_then(Value::as_str)
        .ok_or("Lokalny model nie ma aliasu SHA-256")?;
    let alias = id.strip_prefix("sha256:").unwrap_or(id);
    if !valid_hex_sha256(alias) {
        return Err("Uruchom llama-server z aliasem SHA-256 modelu");
    }
    Ok(alias.to_owned())
}

#[cfg(test)]
fn acquire_diagnostic() -> Option<LocalOperationPermit> {
    acquire_local_operation().ok()
}

pub(crate) fn parse_exact_uci_answer(content: &str) -> Result<String, String> {
    let answer = content.trim();
    let b = answer.as_bytes();
    if !(b.len() == 4 || b.len() == 5)
        || !(b'a'..=b'h').contains(&b[0])
        || !(b'1'..=b'8').contains(&b[1])
        || !(b'a'..=b'h').contains(&b[2])
        || !(b'1'..=b'8').contains(&b[3])
        || (b.len() == 5 && !matches!(b[4], b'q' | b'r' | b'b' | b'n'))
    {
        return Err("Model nie zwrócił jednoznacznego ruchu UCI".into());
    }
    // Move legality is checked by Arena, never inferred from the model text.
    Ok(answer.to_owned())
}

#[cfg(target_os = "android")]
pub(crate) async fn infer_local_uci(job: &Value) -> Result<String, String> {
    let validated: crate::PendingWorkerJob = serde_json::from_value(job.clone())
        .map_err(|_| "Nieprawidłowa struktura zadania")?;
    if !crate::validate_pending_worker_job(&validated) {
        return Err("Nieprawidłowy wariant lub lista ruchów".into());
    }
    let expected = job.get("model_sha256").and_then(Value::as_str)
        .ok_or("Brak SHA-256 wymaganego modelu")?;
    let fen = job.get("fen").and_then(Value::as_str)
        .ok_or("Brak pozycji FEN")?;
    let timeout = job.get("timeout_seconds").and_then(Value::as_u64)
        .ok_or("Brak limitu czasu")?;
    let tokens = job.get("max_tokens").and_then(Value::as_u64)
        .ok_or("Brak limitu tokenów")?;
    if !valid_hex_sha256(expected) || fen.len() > 120 || fen.split(' ').count() != 6
        || !fen.bytes().all(|b|
            b.is_ascii_alphanumeric() || matches!(b, b'/' | b' ' | b'-'))
        || !(1..=600).contains(&timeout) || !(1..=1024).contains(&tokens) {
        return Err("Nieprawidłowe dane zadania inferencji".into());
    }
    let client = crate::tls::client_builder()
        .no_proxy()
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(timeout))
        .build()
        .map_err(|_| "Brak klienta lokalnego silnika".to_owned())?;

    // A model swap is detectable by the advertised alias. This still is NOT
    // a file digest check: do not equate it with trusted GGUF verification.
    let models_response = client.get(format!("{LOCAL_SERVER}/v1/models"))
        .send().await.map_err(|_| "Brak llama.cpp na tym telefonie (127.0.0.1:8088)")?;
    if !models_response.status().is_success() {
        return Err("Lokalny llama.cpp nie potwierdził załadowanego modelu".into());
    }
    let models_bytes = models_response.bytes().await
        .map_err(|_| "Brak listy lokalnych modeli".to_owned())?;
    if models_bytes.len() > 64 * 1024 {
        return Err("Zbyt duża odpowiedź lokalnego silnika".into());
    }
    let models: Value = serde_json::from_slice(&models_bytes)
        .map_err(|_| "Nieprawidłowa lista modeli llama.cpp".to_owned())?;
    if !model_alias_matches(&models, expected) {
        return Err("Załadowany lokalny model nie zgadza się z SHA-256 przydziału (alias)".into());
    }
    // Arena supplies an exact canonical list of legal moves in protocol v2.
    // Restrict the LOCAL language model with llama.cpp GBNF, then recheck the
    // answer here. Arena independently verifies legality once again.
    let rules = if validated.variant.as_deref() == Some("elimination") {
        "You are playing Elimination Chess. Capturing the opposing king ends the game; check and checkmate do not restrict moves."
    } else { "You are playing standard chess." };
    let legal_moves: Vec<&str> = validated.legal_moves.as_ref()
        .map(|moves| moves.iter().map(String::as_str).collect()).unwrap_or_default();
    let prompt = if legal_moves.is_empty() {
        format!(
            "{rules} Output exactly one UCI move with no explanation.\nFEN: {fen}\nUCI:"
        )
    } else {
        format!(
            "{rules} Choose exactly ONE move from this legal list and output only its UCI.\nFEN: {fen}\nLegal UCI moves: {}\nUCI:",
            legal_moves.join(", "),
        )
    };
    let mut request = json!({
        "prompt": prompt,
        "n_predict": tokens.min(64),
        "temperature": 0.0,
        "stream": false,
        "stop": ["\n"],
    });
    if !legal_moves.is_empty() {
        let grammar = format!(
            "root ::= {}",
            legal_moves.iter().map(|mv| format!("\"{mv}\""))
                .collect::<Vec<_>>().join(" | "),
        );
        request["grammar"] = json!(grammar);
    }
    let response = client.post(format!("{LOCAL_SERVER}/completion"))
        .json(&request)
        .send().await.map_err(|_| "Lokalna inferencja nie zakończyła się w limicie")?;
    if !response.status().is_success() {
        return Err("Silnik telefonu odrzucił żądanie inferencji".into());
    }
    let bytes = response.bytes().await
        .map_err(|_| "Nie można odczytać ruchu modelu".to_owned())?;
    if bytes.len() > 64 * 1024 {
        return Err("Zbyt duża odpowiedź lokalnego modelu".into());
    }
    let result: Value = serde_json::from_slice(&bytes)
        .map_err(|_| "Silnik zwrócił nieprawidłowy JSON".to_owned())?;
    let generated = result.get("content").and_then(Value::as_str)
        .ok_or("Silnik nie zwrócił tekstu ruchu")?;
    let proposed = parse_exact_uci_answer(generated)?;
    if !legal_moves.is_empty() && !legal_moves.contains(&proposed.as_str()) {
        return Err("Lokalny model wybrał ruch poza listą legalnych ruchów Areny".into());
    }
    Ok(proposed)
}

#[cfg(test)]
mod tests {
    use super::{model_alias_matches, parse_exact_uci_answer, parse_model_alias, acquire_diagnostic, acquire_generation, acquire_local_operation, generation_active};
    use serde_json::json;

    #[test]
    fn diagnostic_and_generation_exclude_each_other_without_false_running() {
        let diagnostic = acquire_diagnostic().unwrap();
        assert!(!generation_active());
        assert!(acquire_diagnostic().is_none());
        assert!(acquire_generation().is_err());
        drop(diagnostic);
        let generation = acquire_generation().unwrap();
        assert!(generation_active());
        assert!(acquire_diagnostic().is_none());
        assert!(std::thread::spawn(|| acquire_local_operation().is_err()).join().unwrap());
        drop(generation);

        let operation = acquire_local_operation().unwrap();
        assert!(!generation_active());
        assert!(acquire_generation().is_err());
        assert_eq!(acquire_local_operation().err().unwrap(), "Inna lokalna operacja Workera jest w toku");
        operation.name("porównanie silników");
        assert!(acquire_local_operation().err().unwrap().starts_with("Teraz trwa: porównanie silników."));
        drop(operation);
        // The next holder never inherits the old name.
        let unnamed = acquire_local_operation().unwrap();
        assert_eq!(acquire_local_operation().err().unwrap(), "Inna lokalna operacja Workera jest w toku");
        drop(unnamed);
        assert!(acquire_diagnostic().is_some());
        assert!(!generation_active());
        let native = super::acquire_native_generation().unwrap();
        let (release, wait) = std::sync::mpsc::channel();
        let (ready, entered) = std::sync::mpsc::channel();
        let owner = std::thread::spawn(move || {
            let _native = native;
            ready.send(()).unwrap();
            wait.recv().unwrap();
        });
        entered.recv().unwrap();
        assert!(acquire_generation().is_err());
        assert!(acquire_local_operation().is_err());
        assert!(super::acquire_native_generation().is_err());
        assert!(acquire_diagnostic().is_none());
        release.send(()).unwrap();
        owner.join().unwrap();
        assert!(acquire_local_operation().is_ok());

        let mut routed = super::acquire_native_generation().unwrap();
        assert!(!generation_active());
        routed.mark_legacy_generation();
        assert!(generation_active());
        assert!(acquire_local_operation().is_err());
        assert!(acquire_diagnostic().is_none());
        drop(routed);
        assert!(!generation_active());
        assert!(acquire_local_operation().is_ok());
    }

    #[test]
    fn diagnostic_alias_parser_rejects_ambiguous_or_malformed_models() {
        let sha = "a".repeat(64);
        for id in [sha.clone(), format!("sha256:{sha}")] {
            assert_eq!(parse_model_alias(json!({"data":[{"id":id}]}).to_string().as_bytes()).unwrap(), sha);
        }
        for bad in [json!({"data":[]}), json!({"data":[{"id":"wrong"}]}),
                    json!({"data":[{"id":sha},{"id":"other"}]}), json!({"data":[{}]})] {
            assert!(parse_model_alias(bad.to_string().as_bytes()).is_err());
        }
        assert!(parse_model_alias(b"not json").is_err());
    }

    #[test]
    fn only_exact_uci_is_accepted() {
        for move_uci in ["e2e4", "g1f3", "a7a8q", "a2a1n"] {
            assert_eq!(parse_exact_uci_answer(move_uci).unwrap(), move_uci);
        }
        for bad in ["e2e4\nmore", "Move: e2e4", "e2e4.", "e9e4",
                    "e2e4q\nb2b4", "a7a8k", "", "e2e4 e7e5"] {
            assert!(parse_exact_uci_answer(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn model_routing_alias_must_match_exactly() {
        let sha = "a".repeat(64);
        assert!(model_alias_matches(&json!({"data":[{"id":sha}]}), &sha));
        assert!(model_alias_matches(&json!({"data":[{"id":format!("sha256:{sha}")}]}), &sha));
        assert!(!model_alias_matches(&json!({"data":[{"id":"some-other-model"}]}), &sha));
        assert!(!model_alias_matches(&json!({"data":[{"id":sha},{"id":"other"}]}), &sha));
    }
}
