//! Observe the installed version and report it through the bound native token.
//! Android adds the Package Manager versionCode; desktop (Windows, Linux) only
//! declares its app version, so the Arena never treats it as a confirmed install.
use std::time::Duration;

use reqwest::StatusCode;
use serde::{Deserialize, Serialize};

use crate::android_update_coordinator::{random_nonce, system_unix_ms};
#[cfg(target_os = "android")]
use crate::android_update_coordinator::PHONE_PROTOCOL_VERSION;

#[derive(Serialize)]
struct VersionObservation<'a> {
    schema_version: u8,
    report_id: String,
    app_version: &'a str,
    installed_version_code: Option<u64>,
    selected_channel: &'a str,
    protocol_version: Option<u8>,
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

#[cfg(target_os = "android")]
fn installed_version_code() -> Option<u64> {
    crate::android_update_package_manager::inspect_installed_worker_identity()
        .ok().map(|identity| identity.long_version_code)
        .filter(|code| (1..=(1_u64 << 53) - 1).contains(code))
}

// Desktop builds have no Package Manager: only the declared app version is sent.
#[cfg(not(target_os = "android"))]
fn installed_version_code() -> Option<u64> {
    None
}

#[cfg(target_os = "android")]
fn protocol_version() -> Option<u8> {
    // #829: the native executor announces protocol 4 when enabled.
    Some(if crate::android_native_executor::NATIVE_DISPATCH_ENABLED {
        crate::android_native_readiness::NATIVE_PROTOCOL_VERSION
    } else {
        PHONE_PROTOCOL_VERSION
    })
}

#[cfg(not(target_os = "android"))]
fn protocol_version() -> Option<u8> {
    None
}

fn evidence_kind(installed_version_code: Option<u64>) -> &'static str {
    if installed_version_code.is_some() { "package_manager" } else { "declared" }
}

pub(crate) async fn send_observation(server: &str, worker_id: &str, channel: &str) -> Result<(), String> {
    crate::WorkerReleaseChannel::parse(channel)?;
    let _credential_use = crate::credential_use_permit()?;
    let token = crate::token_entry()?.get_password(server, worker_id)?;
    let endpoint = crate::credential_vault::coordinator_url(server)?
        .join("api/remote-workers/version-report").map_err(|_| "Nieprawidłowy endpoint raportu wersji")?;
    let installed_version_code = installed_version_code();
    let report = VersionObservation {
        schema_version: 1,
        report_id: random_nonce()?,
        app_version: crate::worker_version(),
        installed_version_code,
        selected_channel: channel,
        protocol_version: protocol_version(),
        evidence_kind: evidence_kind(installed_version_code),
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_report_is_declared_without_version_code() {
        assert_eq!(evidence_kind(None), "declared");
        assert_eq!(evidence_kind(Some(1010)), "package_manager");
        #[cfg(not(target_os = "android"))]
        {
            assert_eq!(installed_version_code(), None);
            assert_eq!(protocol_version(), None);
        }
        let report = VersionObservation {
            schema_version: 1, report_id: "a".repeat(32), app_version: "0.1.9",
            installed_version_code: None, selected_channel: "latest", protocol_version: None,
            evidence_kind: evidence_kind(None), observed_at: 1,
        };
        let value = serde_json::to_value(&report).unwrap();
        assert_eq!(value["installed_version_code"], serde_json::Value::Null);
        assert_eq!(value["protocol_version"], serde_json::Value::Null);
        assert_eq!(value["evidence_kind"], "declared");
    }
}
