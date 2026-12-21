//! Issue #308: authenticated transport of one preserved v4 checkpoint.
//!
//! Downloading and verifying bytes never restores an engine, acknowledges a
//! resume or activates a lease; that belongs to #309. The feature stays off
//! until then. Tokens, checkpoint bytes and fence values never reach the
//! webview, logs or error messages.

use crate::android_update_recovery::InterruptedStopIdentity;
use reqwest::header::HeaderMap;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::time::{Duration, Instant};

pub(crate) const RESUME_CHECKPOINT_TRANSPORT_ENABLED: bool = false;
const MAX_CHECKPOINT_BYTES: usize = 1024 * 1024;
/// All response headers together. hyper already bounds its parse buffer and
/// header count; this rejects anything beyond the agreed metadata afterwards.
const MAX_METADATA_BYTES: usize = 4096;
const MAX_TTL_MS: u64 = 300_000;

fn lower_hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// The exact identity sent in both requests and expected back in both replies.
struct Binding<'a> {
    worker_id: &'a str,
    origin: &'a str,
    stop: &'a InterruptedStopIdentity,
    credential_generation: &'a str,
}

impl Binding<'_> {
    fn request(&self, token: &str, nonce: &str) -> serde_json::Value {
        serde_json::json!({
            "worker_id": self.worker_id, "token": token, "nonce": nonce, "origin": self.origin,
            "job_id": self.stop.job_id, "request_id": self.stop.request_id,
            "checkpoint_sha256": self.stop.checkpoint_sha256,
            "credential_generation": self.credential_generation,
        })
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReservationReply {
    authenticated: bool,
    source: String,
    nonce: String,
    worker_id: String,
    origin: String,
    job_id: String,
    request_id: String,
    checkpoint_sha256: String,
    credential_generation: String,
    state: String,
    resume_available: bool,
    resume_generation_id: String,
    expires_in_ms: u64,
    checkpoint_size: usize,
}

#[derive(Debug)]
struct Reservation {
    generation: String,
    size: usize,
    deadline: Instant,
}

fn verify_reservation(body: &[u8], binding: &Binding, nonce: &str, started: Instant)
    -> Result<Reservation, String> {
    let r: ReservationReply = serde_json::from_slice(body)
        .map_err(|_| "Nieprawidłowa autoryzacja wznowienia")?;
    if !lower_hex(nonce, 32) || !r.authenticated || r.source != "coordinator" || r.nonce != nonce
        || r.worker_id != binding.worker_id || r.origin != binding.origin
        || r.job_id != binding.stop.job_id || r.request_id != binding.stop.request_id
        || r.checkpoint_sha256 != binding.stop.checkpoint_sha256
        || r.credential_generation != binding.credential_generation
        || r.state != "resume_reserved" || r.resume_available
        || !lower_hex(&r.resume_generation_id, 64)
        || !(1..=MAX_TTL_MS).contains(&r.expires_in_ms)
        || !(1..=MAX_CHECKPOINT_BYTES).contains(&r.checkpoint_size) {
        return Err("Autoryzacja wznowienia dotyczy innej partii".into());
    }
    Ok(Reservation {
        generation: r.resume_generation_id, size: r.checkpoint_size,
        // Counted from the request start, so network delay only shortens it.
        deadline: started.checked_add(Duration::from_millis(r.expires_in_ms))
            .ok_or("Nieprawidłowy termin wznowienia")?,
    })
}

fn verify_metadata(headers: &HeaderMap, binding: &Binding, reservation: &Reservation, nonce: &str)
    -> Result<(), String> {
    let total: usize = headers.iter().map(|(name, value)| name.as_str().len() + value.len()).sum();
    let size = reservation.size.to_string();
    // Exactly one value each: a duplicate is ambiguous even when it matches.
    let exact = |name: &str, expected: &str| {
        let mut values = headers.get_all(name).iter();
        values.next().map(|v| v.as_bytes()) == Some(expected.as_bytes()) && values.next().is_none()
    };
    if total > MAX_METADATA_BYTES || headers.contains_key("content-encoding")
        || headers.contains_key("transfer-encoding")
        || !exact("content-type", "application/octet-stream") || !exact("content-length", &size)
        || !exact("x-arena-worker-id", binding.worker_id) || !exact("x-arena-origin", binding.origin)
        || !exact("x-arena-job-id", &binding.stop.job_id)
        || !exact("x-arena-request-id", &binding.stop.request_id)
        || !exact("x-arena-nonce", nonce)
        || !exact("x-arena-resume-generation", &reservation.generation)
        || !exact("x-arena-credential-generation", binding.credential_generation)
        || !exact("x-arena-checkpoint-schema", "1")
        || !exact("x-arena-checkpoint-sha256", &binding.stop.checkpoint_sha256) {
        return Err("Metadane zapisu partii są niezgodne".into());
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CheckpointEnvelope {
    schema_version: u8,
    job_id: String,
    resume_mode: String,
    payload: serde_json::Map<String, serde_json::Value>,
}

/// Digest-verified original bytes, usable only until the reservation ends.
/// Not a proof that any engine restored the game.
#[derive(Debug)]
pub(crate) struct VerifiedCheckpoint {
    bytes: Vec<u8>,
    generation: String,
    deadline: Instant,
}

impl VerifiedCheckpoint {
    fn bytes_at(&self, now: Instant) -> Result<&[u8], String> {
        if now >= self.deadline {
            return Err("Autoryzacja wznowienia wygasła".into());
        }
        Ok(&self.bytes)
    }

    pub(crate) fn bytes(&self) -> Result<&[u8], String> {
        self.bytes_at(Instant::now())
    }

    pub(crate) fn generation_id(&self) -> &str {
        &self.generation
    }
}

fn verify_checkpoint(bytes: Vec<u8>, binding: &Binding, reservation: Reservation)
    -> Result<VerifiedCheckpoint, String> {
    if bytes.len() != reservation.size
        || crate::hexfmt::hex(Sha256::digest(&bytes)) != binding.stop.checkpoint_sha256 {
        return Err("Zapis partii jest uszkodzony".into());
    }
    let checkpoint: CheckpointEnvelope = serde_json::from_slice(&bytes)
        .map_err(|_| "Nieobsługiwany zapis partii")?;
    if checkpoint.schema_version != 1 || checkpoint.job_id != binding.stop.job_id
        || !match checkpoint.resume_mode.as_str() {
            "resume" => !checkpoint.payload.is_empty(),
            "restart" => checkpoint.payload.is_empty(),
            _ => false,
        } {
        return Err("Nieobsługiwany zapis partii".into());
    }
    let verified = VerifiedCheckpoint {
        bytes, generation: reservation.generation, deadline: reservation.deadline };
    verified.bytes()?;
    Ok(verified)
}

async fn authorize_at(endpoint: reqwest::Url, client: &reqwest::Client, binding: &Binding<'_>,
                      token: &str) -> Result<Reservation, String> {
    let nonce = crate::android_update_coordinator::random_nonce()?;
    let started = Instant::now();
    let response = client.post(endpoint).json(&binding.request(token, &nonce))
        .send().await.map_err(|_| "Brak odpowiedzi dla wznowienia")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Koordynator odmówił wznowienia".into());
    }
    let body = crate::bounded_response_bytes(response, 4096).await?;
    verify_reservation(&body, binding, &nonce, started)
}

async fn download_at(endpoint: reqwest::Url, client: &reqwest::Client, binding: &Binding<'_>,
                     token: &str, reservation: Reservation) -> Result<VerifiedCheckpoint, String> {
    let nonce = crate::android_update_coordinator::random_nonce()?;
    let mut request = binding.request(token, &nonce);
    request["resume_generation_id"] = reservation.generation.as_str().into();
    let response = client.post(endpoint).json(&request)
        .send().await.map_err(|_| "Brak odpowiedzi dla zapisu partii")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Koordynator odmówił wydania zapisu partii".into());
    }
    verify_metadata(response.headers(), binding, &reservation, &nonce)?;
    let bytes = crate::bounded_response_bytes(response, reservation.size).await?;
    verify_checkpoint(bytes, binding, reservation)
}

/// Fetch the checkpoint of exactly one stopped job. Safe to repeat after a lost
/// response or app restart: the coordinator keeps the checkpoint and returns the
/// same reservation until it expires. The caller holds the credential-use permit.
#[cfg(target_os = "android")]
pub(crate) async fn fetch(base: &str, worker_id: &str, stop: &InterruptedStopIdentity)
    -> Result<VerifiedCheckpoint, String> {
    use crate::android_update_coordinator::{coordinator_endpoint, update_http_client, valid_worker_id};
    if !RESUME_CHECKPOINT_TRANSPORT_ENABLED {
        return Err("Wznowienie partii nie jest jeszcze włączone".into());
    }
    if !valid_worker_id(worker_id) || !stop.valid() {
        return Err("Nieprawidłowa tożsamość wznowienia".into());
    }
    let server = crate::credential_vault::coordinator_url(base)?.to_string();
    let authorize = coordinator_endpoint(&server, "resume-authorize")?;
    let download = coordinator_endpoint(&server, "resume-checkpoint")?;
    let origin = authorize.origin().ascii_serialization();
    let (token, generation) = crate::token_entry()?.bound_password(&server, worker_id)?;
    let binding = Binding { worker_id, origin: &origin, stop, credential_generation: &generation };
    let client = update_http_client()?;
    let reservation = authorize_at(authorize, &client, &binding, &token).await?;
    let verified = download_at(download, &client, &binding, &token, reservation).await?;
    // A credential replaced during the transfer must not adopt this checkpoint.
    if crate::token_entry()?.bound_password(&server, worker_id)? != (token, generation) {
        return Err("Zapisane poświadczenie zmieniło się".into());
    }
    Ok(verified)
}

#[cfg(test)]
mod tests {
    use super::*;
    use reqwest::header::{HeaderName, HeaderValue};
    use serde_json::{json, Value};

    const WORKER: &str = "worker_12345678";
    const ORIGIN: &str = "https://arena.example";
    const NONCE: &str = "00112233445566778899aabbccddeeff";
    // Non-ASCII on purpose: size and digest are over UTF-8 bytes, never re-encoded text.
    const RAW: &str = r#"{"job_id":"job_12345678","payload":{"current_fen":"zażółć"},"resume_mode":"resume","schema_version":1}"#;

    fn sha(raw: &str) -> String { crate::hexfmt::hex(Sha256::digest(raw.as_bytes())) }

    fn stop(raw: &str) -> InterruptedStopIdentity {
        InterruptedStopIdentity { job_id: "job_12345678".into(), request_id: "1".repeat(32),
            lease_sha256: "2".repeat(64), checkpoint_sha256: sha(raw) }
    }

    fn binding(stop: &InterruptedStopIdentity) -> Binding<'_> {
        Binding { worker_id: WORKER, origin: ORIGIN, stop,
            credential_generation: "44444444444444444444444444444444" }
    }

    fn reservation(raw: &str) -> Reservation {
        Reservation { generation: "5".repeat(64), size: raw.len(),
            deadline: Instant::now() + Duration::from_secs(300) }
    }

    fn reply(stop: &InterruptedStopIdentity, nonce: &str, size: usize) -> Value {
        json!({"authenticated":true,"source":"coordinator","nonce":nonce,"worker_id":WORKER,
            "origin":ORIGIN,"job_id":stop.job_id,"request_id":stop.request_id,
            "checkpoint_sha256":stop.checkpoint_sha256,"credential_generation":"4".repeat(32),
            "state":"resume_reserved","resume_available":false,"resume_generation_id":"5".repeat(64),
            "expires_in_ms":300_000,"checkpoint_size":size})
    }

    fn metadata(stop: &InterruptedStopIdentity, nonce: &str, size: usize) -> Vec<(&'static str, String)> {
        vec![("content-type", "application/octet-stream".into()), ("content-length", size.to_string()),
            ("x-arena-worker-id", WORKER.into()), ("x-arena-job-id", stop.job_id.clone()),
            ("x-arena-request-id", stop.request_id.clone()), ("x-arena-origin", ORIGIN.into()),
            ("x-arena-nonce", nonce.into()), ("x-arena-resume-generation", "5".repeat(64)),
            ("x-arena-credential-generation", "4".repeat(32)), ("x-arena-checkpoint-schema", "1".into()),
            ("x-arena-checkpoint-sha256", stop.checkpoint_sha256.clone())]
    }

    fn header_map(fields: &[(&'static str, String)]) -> HeaderMap {
        let mut map = HeaderMap::new();
        for (name, value) in fields {
            map.append(HeaderName::from_static(name), HeaderValue::from_str(value).unwrap());
        }
        map
    }

    #[test]
    fn transport_is_off() {
        assert!(!std::hint::black_box(RESUME_CHECKPOINT_TRANSPORT_ENABLED));
    }

    #[test]
    fn reservation_rejects_every_changed_field() {
        let stop = stop(RAW);
        let binding = binding(&stop);
        let parse = |v: &Value| verify_reservation(v.to_string().as_bytes(), &binding, NONCE, Instant::now());
        let good = reply(&stop, NONCE, RAW.len());
        assert!(parse(&good).is_ok());
        for (field, value) in [
            ("authenticated", json!(false)), ("source", json!("worker")), ("nonce", json!("0".repeat(32))),
            ("worker_id", json!("worker_other")), ("origin", json!("https://other.example")),
            ("job_id", json!("job_other_1")), ("request_id", json!("0".repeat(32))),
            ("checkpoint_sha256", json!("0".repeat(64))), ("credential_generation", json!("0".repeat(32))),
            ("state", json!("running")), ("resume_available", json!(true)),
            ("resume_generation_id", json!("A".repeat(64))), ("expires_in_ms", json!(0)),
            ("expires_in_ms", json!(300_001)), ("checkpoint_size", json!(0)),
            ("checkpoint_size", json!(MAX_CHECKPOINT_BYTES + 1)), ("extra", json!(1)),
        ] {
            let mut bad = good.clone();
            bad[field] = value;
            assert!(parse(&bad).is_err(), "{field}");
        }
        let duplicate = good.to_string().replacen('{', &format!("{{\"nonce\":\"{NONCE}\","), 1);
        assert!(verify_reservation(duplicate.as_bytes(), &binding, NONCE, Instant::now()).is_err());
    }

    #[test]
    fn metadata_must_be_exact_single_and_small() {
        let stop = stop(RAW);
        let binding = binding(&stop);
        let reservation = reservation(RAW);
        let check = |fields: &[(&'static str, String)]|
            verify_metadata(&header_map(fields), &binding, &reservation, NONCE);
        let good = metadata(&stop, NONCE, RAW.len());
        check(&good).unwrap();
        for index in 0..good.len() {
            let mut missing = good.clone();
            missing.remove(index);
            assert!(check(&missing).is_err(), "missing {}", good[index].0);
            let mut duplicate = good.clone();
            duplicate.push(good[index].clone());
            assert!(check(&duplicate).is_err(), "duplicate {}", good[index].0);
            let mut changed = good.clone();
            changed[index].1.push('0');
            assert!(check(&changed).is_err(), "changed {}", good[index].0);
        }
        for extra in [("content-encoding", "gzip".to_string()), ("transfer-encoding", "chunked".into()),
                      ("x-padding", "p".repeat(MAX_METADATA_BYTES))] {
            let mut bad = good.clone();
            bad.push(extra);
            assert!(check(&bad).is_err());
        }
    }

    #[test]
    fn checkpoint_requires_exact_bytes_schema_and_job() {
        let verify = |raw: &str, sent: &str| {
            let stop = stop(raw);
            verify_checkpoint(sent.as_bytes().to_vec(), &binding(&stop), reservation(raw))
        };
        let verified = verify(RAW, RAW).unwrap();
        assert_eq!(verified.bytes().unwrap(), RAW.as_bytes());
        assert_eq!(verified.generation_id(), "5".repeat(64));
        assert!(verified.bytes_at(verified.deadline).is_err());
        assert!(verify(RAW, &RAW.replace("zaż", "zaz")).is_err()); // Other size.
        assert!(verify(RAW, &RAW.replace("job_1", "job_2")).is_err()); // Same size, other digest.
        // Correctly hashed but unsupported content is refused too.
        for raw in [RAW.replace("\"schema_version\":1", "\"schema_version\":2"),
                    RAW.replace("job_12345678", "job_87654321"), RAW.replace("\"resume\"", "\"other\""),
                    RAW.replace("\"resume\"", "\"restart\""),
                    RAW.replace("{\"current_fen\":\"zażółć\"}", "{}"),
                    RAW.replacen('{', "{\"extra\":1,", 1), "[]".into()] {
            assert!(verify(&raw, &raw).is_err(), "{raw}");
        }
        let mut late = reservation(RAW);
        late.deadline = Instant::now();
        assert!(verify_checkpoint(RAW.as_bytes().to_vec(), &binding(&stop(RAW)), late).is_err());
    }

    /// Serve one canned response built from the nonce of the received request.
    fn serve(respond: impl FnOnce(&str) -> Vec<u8> + Send + 'static)
        -> (reqwest::Url, std::thread::JoinHandle<Value>) {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/api", listener.local_addr().unwrap()).parse().unwrap();
        let handle = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            let (mut seen, mut chunk) = (Vec::new(), [0u8; 4096]);
            let body = loop {
                let n = stream.read(&mut chunk).unwrap();
                assert!(n > 0, "request ended early");
                seen.extend_from_slice(&chunk[..n]);
                if let Some(end) = seen.windows(4).position(|w| w == b"\r\n\r\n") {
                    if let Ok(body) = serde_json::from_slice::<Value>(&seen[end + 4..]) { break body; }
                }
            };
            stream.write_all(&respond(body["nonce"].as_str().unwrap())).unwrap();
            body
        });
        (url, handle)
    }

    fn http(status: &str, fields: &[(&'static str, String)], body: &[u8]) -> Vec<u8> {
        let mut out = format!("HTTP/1.1 {status}\r\nConnection: close\r\n").into_bytes();
        for (name, value) in fields { out.extend(format!("{name}: {value}\r\n").bytes()); }
        out.extend(b"\r\n");
        out.extend(body);
        out
    }

    fn client() -> reqwest::Client {
        crate::android_update_coordinator::update_http_client().unwrap()
    }

    fn download(respond: impl FnOnce(&str) -> Vec<u8> + Send + 'static)
        -> (Result<VerifiedCheckpoint, String>, Value) {
        let stop = stop(RAW);
        let (url, server) = serve(respond);
        let result = tauri::async_runtime::block_on(
            download_at(url, &client(), &binding(&stop), "secret-token", reservation(RAW)));
        (result, server.join().unwrap())
    }

    #[test]
    fn real_http_exchange_returns_original_bytes() {
        let stop = stop(RAW);
        let expected = stop.checkpoint_sha256.clone();
        let (url, server) = serve(move |nonce| {
            let body = reply(&self::stop(RAW), nonce, RAW.len()).to_string();
            http("200 OK", &[("content-length", body.len().to_string())], body.as_bytes())
        });
        let reserved = tauri::async_runtime::block_on(
            authorize_at(url, &client(), &binding(&stop), "secret-token")).unwrap();
        assert_eq!((reserved.generation.as_str(), reserved.size), ("5".repeat(64).as_str(), RAW.len()));
        let first = server.join().unwrap();
        assert!(first.get("resume_generation_id").is_none());

        let (result, second) = download(|nonce|
            http("200 OK", &metadata(&self::stop(RAW), nonce, RAW.len()), RAW.as_bytes()));
        assert_eq!(result.unwrap().bytes().unwrap(), RAW.as_bytes());
        assert_eq!(second["resume_generation_id"], "5".repeat(64));
        assert_eq!(second["checkpoint_sha256"], expected);
        assert_ne!(first["nonce"], second["nonce"]);
    }

    #[test]
    fn redirect_replay_truncation_and_growth_are_refused() {
        let fields = |nonce: &str| metadata(&stop(RAW), nonce, RAW.len());
        let refused = |respond: Box<dyn FnOnce(&str) -> Vec<u8> + Send>| {
            let error = download(respond).0.unwrap_err();
            assert!(!error.contains("secret-token") && !error.contains("current_fen"));
        };
        // The one-shot listener would hang a client that followed the redirect.
        refused(Box::new(|_| http("302 Found", &[("location", "/elsewhere".into()),
            ("content-length", "0".into())], b"")));
        refused(Box::new(|_| http("409 Conflict", &[("content-length", "0".into())], b"")));
        // A replayed response carries the nonce of an earlier request.
        refused(Box::new(move |_| http("200 OK", &fields(NONCE), RAW.as_bytes())));
        refused(Box::new(move |n| http("200 OK", &fields(n), &RAW.as_bytes()[..RAW.len() - 1])));
        refused(Box::new(|n| {
            let mut fields = metadata(&stop(RAW), n, RAW.len());
            fields[1].1 = (MAX_CHECKPOINT_BYTES + 1).to_string();
            http("200 OK", &fields, RAW.as_bytes())
        }));
        refused(Box::new(|n| {
            let mut fields = metadata(&stop(RAW), n, RAW.len());
            fields.push(("x-padding", "p".repeat(MAX_METADATA_BYTES)));
            http("200 OK", &fields, RAW.as_bytes())
        }));
    }
}
