//! #853: first GGUF download when the Arena does not know whether this phone is
//! idle. The Arena issues a one-time challenge; the phone answers only while it
//! holds the exclusive local-operation permit and its journals are clear. The
//! Arena checks its own records again and keeps the Worker state unchanged.
use serde_json::Value;

/// What `request_with_proof` has just checked; the Arena accepts no other set.
fn observation() -> Value {
    serde_json::json!({
        "schema_version": 1, "local_operation_exclusive": true, "native_cleanup_certain": true,
        "supervisor_clear": true, "stop_outbox_empty": true, "update_hold_absent": true,
        "install_journal_absent": true,
    })
}

fn challenge_id(body: &Value) -> Result<&str, String> {
    let id = body["challenge_id"].as_str().unwrap_or_default();
    if body["state"].as_str() != Some("preparation_challenge")
        || !crate::android_local_llama::valid_hex_sha256(id) {
        return Err("Nieprawidłowa odpowiedź Areny".into());
    }
    Ok(id)
}

fn model_fields(origin: &str, model_id: u64, version_id: u64) -> serde_json::Map<String, Value> {
    let mut fields = serde_json::Map::new();
    fields.insert("origin".into(), origin.into());
    fields.insert("model_id".into(), model_id.into());
    fields.insert("version_id".into(), version_id.into());
    fields
}

/// `refused` is the Arena's answer to the ordinary request. It is returned when
/// no challenge is available (older Arena, or the refusal had another cause).
/// The permit stays held until the Arena confirms the reservation.
#[cfg(target_os = "android")]
pub(crate) async fn request_with_proof(
    base: &str, worker_id: &str, model_id: u64, version_id: u64, refused: String,
) -> Result<(Value, String), String> {
    use crate::android_update_coordinator::{post_preparation, stop_recovery_origin};
    // Also refuses an uncertain native cleanup and an unfinished supervisor handoff.
    let operation = crate::android_local_llama::acquire_local_operation()?;
    operation.name("sprawdzanie przed pobraniem modelu");
    crate::android_model_quic::check_local_resource_clearance()?;
    let mut fields = model_fields(&stop_recovery_origin(base)?, model_id, version_id);
    let Ok((body, _)) = post_preparation(base, worker_id, "resource-challenge", fields.clone(), 4096).await else {
        return Err(refused);
    };
    fields.insert("challenge_id".into(), challenge_id(&body)?.into());
    crate::android_model_quic::check_local_resource_clearance()?;
    fields.insert("observation".into(), observation());
    let reply = post_preparation(base, worker_id, "resource-prove", fields, 8192).await;
    drop(operation);
    reply
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn challenge_reply_is_strict() {
        let good = serde_json::json!({"state": "preparation_challenge", "challenge_id": "a".repeat(64)});
        assert_eq!(challenge_id(&good).unwrap(), "a".repeat(64));
        for bad in [
            serde_json::json!({"state": "resource_reserved", "challenge_id": "a".repeat(64)}),
            serde_json::json!({"state": "preparation_challenge", "challenge_id": "A".repeat(64)}),
            serde_json::json!({"state": "preparation_challenge", "challenge_id": "a".repeat(63)}),
            serde_json::json!({"state": "preparation_challenge"}),
        ] {
            assert!(challenge_id(&bad).is_err());
        }
    }

    #[test]
    fn observation_matches_the_arena_contract() {
        let arena = include_str!("../../../remote_worker_preparation_proof.py");
        let contract = arena.split("OBSERVATION = {").nth(1).unwrap().split('}').next().unwrap();
        let sent = observation();
        let sent = sent.as_object().unwrap();
        assert_eq!(contract.matches(':').count(), sent.len());
        for (name, value) in sent {
            let expected = if value.is_boolean() { "True".to_owned() } else { value.to_string() };
            assert!(contract.contains(&format!("'{name}': {expected}")), "{name}");
        }
        let fields = model_fields("https://arena.example", 1, 2);
        assert_eq!(fields["origin"], "https://arena.example");
        assert_eq!((fields["model_id"].as_u64(), fields["version_id"].as_u64()), (Some(1), Some(2)));
    }
}
