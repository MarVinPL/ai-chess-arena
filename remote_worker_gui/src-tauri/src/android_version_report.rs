//! Observe the installed version and report it through the bound native token.
use std::time::Duration;

use reqwest::StatusCode;
use serde::{Deserialize, Serialize};

use crate::android_update_coordinator::{random_nonce, system_unix_ms, PHONE_PROTOCOL_VERSION};

#[derive(Serialize)]
struct VersionObservation<'a> {
    schema_version: u8,
    report_id: String,
    app_version: &'a str,
    installed_version_code: Option<u64>,
    selected_channel: &'a str,
    protocol_version: u8,
    evidence_kind: &'static str,
    observed_at: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReportReply {
    authenticated: bool,
    source: String,
    worker_id: String,
    nonce: String,
    report_id: String,
    status: ReportStatus,
    received_at: u64,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum ReportStatus {
    Accepted,
    Duplicate,
}

pub(crate) async fn send_observation(server: &str, worker_id: &str, channel: &str) -> Result<(), String> {
    crate::WorkerReleaseChannel::parse(channel)?;
    let _credential_use = crate::credential_use_permit()?;
    let token = crate::token_entry()?.get_password(server, worker_id)?;
    let endpoint = crate::credential_vault::coordinator_url(server)?
        .join("api/remote-workers/version-report").map_err(|_| "Nieprawidłowy endpoint raportu wersji")?;
    let installed_version_code = crate::android_update_package_manager::inspect_installed_worker_identity()
        .ok().map(|identity| identity.long_version_code)
        .filter(|code| (1..=(1_u64 << 53) - 1).contains(code));
    let report = VersionObservation {
        schema_version: 1,
        report_id: random_nonce()?,
        app_version: crate::worker_version(),
        installed_version_code,
        selected_channel: channel,
        protocol_version: PHONE_PROTOCOL_VERSION,
        evidence_kind: if installed_version_code.is_some() { "package_manager" } else { "declared" },
        observed_at: system_unix_ms()? / 1000,
    };
    let client = crate::tls::client_builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(8))
        .build().map_err(|_| "Błąd klienta HTTPS")?;

    for delay in [0, 250, 1000] {
        if delay > 0 {
            tokio::time::sleep(Duration::from_millis(delay)).await;
        }
        let nonce = random_nonce()?;
        let response = match client.post(endpoint.clone()).json(&serde_json::json!({
            "worker_id": worker_id, "token": token.as_str(), "nonce": nonce,
            "report": &report,
        })).send().await {
            Ok(response) => response,
            Err(_) => continue,
        };
        match response.status() {
            StatusCode::OK => {
                let reply: ReportReply = crate::bounded_json_response(response, 4096).await?;
                if reply.authenticated && reply.source == "coordinator"
                    && reply.worker_id == worker_id && reply.nonce == nonce
                    && reply.report_id == report.report_id && reply.received_at > 0
                    && matches!(reply.status, ReportStatus::Accepted | ReportStatus::Duplicate)
                {
                    return Ok(());
                }
                return Err("Niezgodne potwierdzenie raportu wersji".into());
            }
            status if status == StatusCode::TOO_MANY_REQUESTS || status.is_server_error() => continue,
            _ => return Err("Arena odrzuciła raport wersji Workera".into()),
        }
    }
    Err("Arena nie potwierdziła raportu wersji Workera".into())
}
