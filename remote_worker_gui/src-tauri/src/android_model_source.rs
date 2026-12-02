//! Trusted-source gate for Android GGUF downloads.
//!
//! Inputs must originate from Arena's approved model registry, not JavaScript.
//! This module does not start a transfer or permit arbitrary URLs.
use reqwest::Url;
use crate::android_model_cache::{valid_digest, MAX_MODEL_BYTES};

#[derive(Clone, Debug)]
pub(crate) struct ApprovedGguf {
    pub(crate) model_id: u64,
    pub(crate) version_id: u64,
    pub(crate) decision_id: u64,
    pub(crate) sha256: String,
    pub(crate) size_bytes: u64,
    pub(crate) source_url: String,
}

fn safe_component(raw: &str) -> bool {
    !raw.is_empty() && raw.len() <= 128
        && raw.bytes().all(|b| b.is_ascii_alphanumeric()
            || matches!(b, b'-' | b'_' | b'.'))
        && raw != "." && raw != ".."
        && !raw.starts_with('.')
}

/// Hugging Face repository names and exact revisions must be provided by
/// the trusted registry; only an exact model file URL is permitted.
/// Reject credentials, ports, query strings, fragments, encoded slashes and
/// extra path segments. Redirects must be inspected separately by downloader.
pub(crate) fn validate_model_source(source: &ApprovedGguf) -> Result<Url, String> {
    if source.model_id == 0 || source.version_id == 0 || source.decision_id == 0
        || !valid_digest(&source.sha256) || !(4..=MAX_MODEL_BYTES).contains(&source.size_bytes) {
        return Err("Niezaufane metadane GGUF".into());
    }
    let url = Url::parse(&source.source_url)
        .map_err(|_| "Nieprawidłowy adres pobierania GGUF")?;
    if url.scheme() != "https" || url.host_str() != Some("huggingface.co")
        || url.port().is_some() || !url.username().is_empty()
        || url.password().is_some() || url.query().is_some()
        || url.fragment().is_some() {
        return Err("Niezatwierdzone źródło GGUF".into());
    }
    let segments: Vec<_> = url.path_segments()
        .ok_or("Nieprawidłowa ścieżka GGUF")?.collect();
    // /{owner}/{repo}/resolve/{exact-revision}/{filename.gguf}
    if segments.len() != 5 || segments[2] != "resolve"
        || !segments[..4].iter().all(|s| safe_component(s))
        || !safe_component(segments[4])
        || !segments[4].ends_with(".gguf")
        || segments[4].len() <= 5 {
        return Err("Niezatwierdzona ścieżka GGUF".into());
    }
    // A single reproducible object per registry entry. Branch names such as
    // main would be mutable and must not be treated as a pinned revision.
    if segments[3].len() != 40
        || !segments[3].bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("Wymagana dokładna rewizja modelu".into());
    }
    Ok(url)
}

/// Bind authenticated Arena job's exact model digest to an entry fetched
/// independently from the approved DB registry. Neither job JSON nor WebView
/// may choose source_url/size. This is necessary but NOT sufficient for a
/// download: trusted coordinator must still verify assignment/lease and STOP.
pub(crate) fn bind_approved_model_to_job(
    assigned_model_sha256: &str,
    registry_model: &ApprovedGguf,
) -> Result<Url, String> {
    if !valid_digest(assigned_model_sha256) {
        return Err("Przydział Areny nie zawiera prawidłowego SHA-256 modelu".into());
    }
    if assigned_model_sha256 != registry_model.sha256 {
        return Err("Model z rejestru nie odpowiada przydziałowi Areny".into());
    }
    validate_model_source(registry_model)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn candidate(url: &str) -> ApprovedGguf {
        ApprovedGguf {
            model_id: 1, version_id: 2, decision_id: 3,
            sha256: "a".repeat(64),
            size_bytes: 4096,
            source_url: url.into(),
        }
    }
    fn source() -> String {
        format!("https://huggingface.co/owner/repo/resolve/{}/model.Q4_K_M.gguf",
            "1".repeat(40))
    }

    #[test]
    fn bound_registry_model_must_match_authenticated_job_digest() {
        let approved = candidate(&source());
        assert!(bind_approved_model_to_job(&approved.sha256, &approved).is_ok());
        assert!(bind_approved_model_to_job(&"b".repeat(64), &approved).is_err());
        assert!(bind_approved_model_to_job(&"A".repeat(64), &approved).is_err());
        assert!(bind_approved_model_to_job("user-controlled-url", &approved).is_err());
    }

    #[test]
    fn assigned_digest_does_not_authorize_unpinned_registry_source() {
        let mut approved = candidate(&source());
        approved.source_url = approved.source_url.replace(
            &"1".repeat(40), "main");
        assert!(bind_approved_model_to_job(&approved.sha256, &approved).is_err());
        approved.source_url = source();
        approved.size_bytes = MAX_MODEL_BYTES + 1;
        assert!(bind_approved_model_to_job(&approved.sha256, &approved).is_err());
    }

    #[test]
    fn pinned_hf_repo_gguf_is_accepted() {
        assert!(validate_model_source(&candidate(&source())).is_ok());
    }

    #[test]
    fn rejects_cross_origin_unpinned_or_credential_urls() {
        let correct = source();
        for bad in [
            correct.replace("https://", "http://"),
            correct.replace("huggingface.co", "huggingface.co.evil.test"),
            correct.replace("/resolve/", "/blob/"),
            correct.replace(&"1".repeat(40), "main"),
            correct.replace(".gguf", ".bin"),
            correct.replace("owner/repo", "owner/repo/other"),
            format!("{correct}?download=true"),
            format!("{correct}#bad"),
            correct.replace("https://", "https://user:password@"),
            correct.replace("huggingface.co/", "huggingface.co:8443/"),
            correct.replace("model.", "model%2F."),
        ] {
            assert!(validate_model_source(&candidate(&bad)).is_err(), "{bad}");
        }
    }

    #[test]
    fn rejects_unverified_digest_and_size() {
        let mut c = candidate(&source());
        c.sha256 = "A".repeat(64);
        assert!(validate_model_source(&c).is_err());
        c.sha256 = "a".repeat(64);
        c.size_bytes = MAX_MODEL_BYTES + 1;
        assert!(validate_model_source(&c).is_err());
    }
}
