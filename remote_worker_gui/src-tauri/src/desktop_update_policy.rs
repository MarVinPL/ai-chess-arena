//! Issue #724, stage 1: fail-closed policy for signed Windows Worker updates.
//!
//! The Tauri updater plugin verifies the minisign signature of downloaded
//! bytes, the signed version (`requireSignedVersion`) and refuses downgrades.
//! This module adds the project-specific rules that the plugin cannot know:
//!
//! * the updater is enabled only with a syntactically valid minisign public
//!   key and exactly the two reviewed endpoints (no key = updater OFF);
//! * only versions newer than the installed one: stable `X.Y.Z` on the Latest
//!   channel, also `X.Y.Z-test.N` on the Nord (test) channel;
//! * only the Windows x86_64 NSIS asset of the matching
//!   `worker-windows-vX.Y.Z` GitHub Release of this repository, or its copy
//!   on the Arena server;
//! * bounded release notes and a well-formed minisign signature.
//!
//! The private signing key never appears here: it lives only in a GitHub
//! Secret of a protected environment (see `WINDOWS_UPDATER.md`).
//! Stage 3: installation runs only after an explicit user click bound to the
//! exact version the user saw (`install_matches_consent`); the plugin then
//! verifies the downloaded bytes again before starting the NSIS installer.

use base64::Engine as _;

/// Manifest of the official channel (Latest); also the one endpoint in tauri.conf.json.
pub(crate) const UPDATE_ENDPOINT: &str =
    "https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-stable/latest.json";
/// Copy on the Arena server (#949). The plugin asks it only when the first one fails.
pub(crate) const FALLBACK_ENDPOINT: &str = "https://arena.148-113-182-137.sslip.io/aktualizacje/windows.json";
/// Installers named by that copy; signature and version are checked the same way.
const MIRROR_PREFIX: &str = "https://apk.148-113-182-137.sslip.io/releases/worker-windows-v";
/// Manifest of the test channel (Nord). Same key, same release asset rules.
pub(crate) const NORD_ENDPOINT: &str =
    "https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-nord/latest.json";

/// Update channel chosen in the GUI. Only these two reviewed feeds exist.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum UpdateChannel {
    /// Official stable releases `X.Y.Z` only.
    Latest,
    /// Test releases `X.Y.Z-test.N` and stable releases.
    Nord,
}

impl UpdateChannel {
    /// GUI values: the shared channel select uses `latest` and `pre-release`.
    pub(crate) fn from_gui(raw: &str) -> Option<Self> {
        match raw {
            "latest" => Some(Self::Latest),
            "pre-release" | "nord" => Some(Self::Nord),
            _ => None,
        }
    }

    /// The plugin asks the next address only when the previous one fails.
    /// The Arena copy mirrors official releases only, so Nord has no fallback.
    pub(crate) fn endpoints(self) -> &'static [&'static str] {
        match self {
            Self::Latest => &[UPDATE_ENDPOINT, FALLBACK_ENDPOINT],
            Self::Nord => &[NORD_ENDPOINT],
        }
    }
}

/// `X.Y.Z` or `X.Y.Z-test.N`. A stable release sorts above its own test builds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct WorkerVersion {
    core: [u64; 3],
    test: Option<u64>,
}

impl WorkerVersion {
    pub(crate) fn parse(raw: &str) -> Option<Self> {
        let (core, test) = match raw.split_once("-test.") {
            None => (raw, None),
            Some((core, number)) => (core, Some(number)),
        };
        let core = stable_version(core)?;
        let test = match test {
            None => None,
            Some(n) if !n.is_empty() && n.len() <= 9 && n.bytes().all(|c| c.is_ascii_digit())
                && !n.starts_with('0') => Some(n.parse().ok()?),
            Some(_) => return None,
        };
        Some(Self { core, test })
    }

    pub(crate) fn is_test(&self) -> bool {
        self.test.is_some()
    }
}

impl PartialOrd for WorkerVersion {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for WorkerVersion {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        // None (stable) > Some(test) for the same core version.
        self.core.cmp(&other.core).then_with(|| match (self.test, other.test) {
            (None, None) => std::cmp::Ordering::Equal,
            (None, Some(_)) => std::cmp::Ordering::Greater,
            (Some(_), None) => std::cmp::Ordering::Less,
            (Some(a), Some(b)) => a.cmp(&b),
        })
    }
}
const RELEASE_PATH_PREFIX: &str = "/MarVinPL/ai-chess-arena/releases/download/worker-windows-v";
const MAX_PUBKEY_B64_LEN: usize = 1024;
const MAX_SIGNATURE_B64_LEN: usize = 4096;
const MAX_NOTES_CHARS: usize = 8 * 1024;

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum UpdaterState {
    /// No reviewed public key or endpoint: the plugin is not registered.
    NotConfigured,
    /// Plugin registered with a valid key and the reviewed endpoint.
    Configured,
}

/// What the Worker may tell the GUI about a candidate. No URL, no signature.
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub(crate) struct WindowsUpdateCandidate {
    pub version: String,
    pub notes: Option<String>,
}

/// Strict stable `X.Y.Z` (no `v`, no pre-release, no build metadata).
pub(crate) fn stable_version(raw: &str) -> Option<[u64; 3]> {
    let parts: Vec<_> = raw.split('.').collect();
    if parts.len() != 3 { return None; }
    let mut out = [0u64; 3];
    for (slot, part) in out.iter_mut().zip(parts) {
        if part.is_empty() || part.len() > 9 || !part.bytes().all(|c| c.is_ascii_digit())
            || (part.len() > 1 && part.starts_with('0')) {
            return None;
        }
        *slot = part.parse().ok()?;
    }
    Some(out)
}

/// The Tauri `pubkey` value is base64 of the whole minisign `.pub` file.
pub(crate) fn valid_public_key(pubkey_b64: &str) -> bool {
    let trimmed = pubkey_b64.trim();
    if trimmed.is_empty() || trimmed.len() > MAX_PUBKEY_B64_LEN { return false; }
    let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(trimmed) else { return false; };
    let Ok(text) = std::str::from_utf8(&bytes) else { return false; };
    let mut lines = text.lines();
    let Some(comment) = lines.next() else { return false; };
    if !comment.starts_with("untrusted comment:") { return false; }
    minisign_verify::PublicKey::decode(text).is_ok()
}

/// The manifest `signature` value is base64 of the whole minisign `.sig` file.
/// Format only: the plugin verifies it against the downloaded bytes.
pub(crate) fn well_formed_signature(signature_b64: &str) -> bool {
    if signature_b64.is_empty() || signature_b64.len() > MAX_SIGNATURE_B64_LEN { return false; }
    let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(signature_b64) else { return false; };
    let Ok(text) = std::str::from_utf8(&bytes) else { return false; };
    minisign_verify::Signature::decode(text).is_ok()
}

/// Updater configuration from `tauri.conf.json` (`plugins.updater`).
/// Anything other than the reviewed shape keeps the updater OFF.
pub(crate) fn updater_state(plugin_config: Option<&serde_json::Value>) -> UpdaterState {
    let Some(config) = plugin_config.and_then(|value| value.as_object()) else {
        return UpdaterState::NotConfigured;
    };
    let pubkey_ok = config.get("pubkey").and_then(|v| v.as_str()).is_some_and(valid_public_key);
    let endpoints_ok = config.get("endpoints").and_then(|v| v.as_array())
        .is_some_and(|list| list.iter().map(|v| v.as_str()).eq([Some(UPDATE_ENDPOINT), Some(FALLBACK_ENDPOINT)]));
    let signed_version_ok = config.get("requireSignedVersion").and_then(|v| v.as_bool()) == Some(true);
    let dangerous = ["dangerousInsecureTransportProtocol", "dangerousAcceptInvalidCerts",
        "dangerousAcceptInvalidHostnames", "allowDowngrades"]
        .iter().any(|key| config.get(*key).and_then(|v| v.as_bool()) == Some(true));
    if pubkey_ok && endpoints_ok && signed_version_ok && !dangerous {
        UpdaterState::Configured
    } else {
        UpdaterState::NotConfigured
    }
}

/// Exact GitHub-renamed NSIS asset name for `productName` "AI Chess Arena Worker".
pub(crate) fn expected_asset_name(version: &str) -> String {
    format!("AI.Chess.Arena.Worker_{version}_x64-setup.exe")
}

/// Download URL must be the NSIS asset of `worker-windows-v{version}` in this repo
/// or its copy on the Arena server.
pub(crate) fn allowed_download_url(url: &str, version: &str) -> bool {
    let Ok(parsed) = reqwest::Url::parse(url) else { return false; };
    if url == format!("{MIRROR_PREFIX}{version}/{}", expected_asset_name(version)) { return true; }
    let expected_path = format!("{RELEASE_PATH_PREFIX}{version}/{}", expected_asset_name(version));
    parsed.scheme() == "https" && parsed.host_str() == Some("github.com")
        && parsed.port().is_none() && parsed.username().is_empty() && parsed.password().is_none()
        && parsed.query().is_none() && parsed.fragment().is_none()
        && parsed.path() == expected_path
}

/// Decide whether a candidate reported by the plugin may be shown to the user.
/// `None` = no acceptable update (including every malformed case).
pub(crate) fn accept_candidate(
    installed_version: &str,
    candidate_version: &str,
    target: &str,
    download_url: &str,
    signature_b64: &str,
    notes: Option<&str>,
    channel: UpdateChannel,
) -> Option<WindowsUpdateCandidate> {
    let installed = WorkerVersion::parse(installed_version)?;
    let candidate = WorkerVersion::parse(candidate_version)?;
    // Latest never offers a test build; Nord offers both. Never a downgrade.
    if channel == UpdateChannel::Latest && candidate.is_test() { return None; }
    if candidate <= installed { return None; }
    if !matches!(target, "windows-x86_64" | "windows-x86_64-nsis") { return None; }
    if !allowed_download_url(download_url, candidate_version) { return None; }
    if !well_formed_signature(signature_b64) { return None; }
    let notes = match notes.map(str::trim).filter(|text| !text.is_empty()) {
        None => None,
        Some(text) if text.chars().count() <= MAX_NOTES_CHARS
            && !text.chars().any(|c| c.is_control() && c != '\n' && c != '\t' && c != '\r') =>
            Some(text.to_owned()),
        Some(_) => return None,
    };
    Some(WindowsUpdateCandidate { version: candidate_version.to_owned(), notes })
}

/// Largest installer the Worker accepts from the updater (current build ~3.6 MiB).
pub(crate) const MAX_INSTALLER_BYTES: usize = 256 * 1024 * 1024;

/// Stage 3: the user consents to one exact version. A fresh check right before
/// download must offer exactly that version; anything else is refused, so a
/// manifest that changes between the click and the download is never installed.
pub(crate) fn install_matches_consent(
    candidate: Option<&WindowsUpdateCandidate>,
    consented_version: &str,
) -> bool {
    WorkerVersion::parse(consented_version).is_some()
        && candidate.is_some_and(|row| row.version == consented_version)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    // Test-only key material: a throwaway key pair generated for these fixtures.
    // Its private half was destroyed right after signing; it is NOT the release key
    // and is never written to tauri.conf.json.
    const TEST_PUBKEY_B64: &str = include_str!("../tests/fixtures/updater-test.pub.b64");
    const TEST_SIGNATURE_B64: &str = include_str!("../tests/fixtures/updater-test.sig.b64");

    fn url(version: &str) -> String {
        format!("https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-v{version}/AI.Chess.Arena.Worker_{version}_x64-setup.exe")
    }

    fn configured() -> serde_json::Value {
        json!({"pubkey": TEST_PUBKEY_B64.trim(), "endpoints": [UPDATE_ENDPOINT, FALLBACK_ENDPOINT], "requireSignedVersion": true})
    }

    #[test]
    fn stable_versions_only() {
        assert_eq!(stable_version("0.1.6"), Some([0, 1, 6]));
        assert_eq!(stable_version("10.20.30"), Some([10, 20, 30]));
        for bad in ["", "v0.1.6", "0.1", "0.1.6.1", "0.1.6-rc.1", "0.1.6+build", "01.1.6", "0.1.x", " 0.1.6", "1234567890.0.0"] {
            assert_eq!(stable_version(bad), None, "{bad}");
        }
    }

    #[test]
    fn public_key_must_be_a_minisign_key() {
        assert!(valid_public_key(TEST_PUBKEY_B64));
        assert!(!valid_public_key(""));
        assert!(!valid_public_key("not base64 !!"));
        let not_minisign = base64::engine::general_purpose::STANDARD.encode("untrusted comment: x\nAAAA\n");
        assert!(!valid_public_key(&not_minisign));
        let no_comment = base64::engine::general_purpose::STANDARD.encode("RWQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n");
        assert!(!valid_public_key(&no_comment));
        // A signature is not a public key.
        assert!(!valid_public_key(TEST_SIGNATURE_B64));
    }

    #[test]
    fn repository_config_enables_updater_with_owner_key() {
        // Issue #724: the owner's public key (id FF40658E0BC01354) is in tauri.conf.json.
        let conf: serde_json::Value = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let updater = conf.pointer("/plugins/updater");
        assert_eq!(updater_state(updater), UpdaterState::Configured);
        assert_ne!(updater.unwrap()["pubkey"].as_str().unwrap().trim(), TEST_PUBKEY_B64.trim());
    }

    #[test]
    fn missing_or_unreviewed_config_keeps_updater_off() {
        assert_eq!(updater_state(None), UpdaterState::NotConfigured);
        assert_eq!(updater_state(Some(&json!({"pubkey": "", "endpoints": [UPDATE_ENDPOINT, FALLBACK_ENDPOINT], "requireSignedVersion": true}))), UpdaterState::NotConfigured);
        assert_eq!(updater_state(Some(&configured())), UpdaterState::Configured);
        let mut other_endpoint = configured();
        other_endpoint["endpoints"] = json!(["https://example.com/latest.json"]);
        assert_eq!(updater_state(Some(&other_endpoint)), UpdaterState::NotConfigured);
        let mut extra_endpoint = configured();
        for endpoints in [json!([UPDATE_ENDPOINT]), json!([FALLBACK_ENDPOINT, UPDATE_ENDPOINT]),
            json!([UPDATE_ENDPOINT, "https://example.com/latest.json"]),
            json!([UPDATE_ENDPOINT, FALLBACK_ENDPOINT, FALLBACK_ENDPOINT])] {
            extra_endpoint["endpoints"] = endpoints;
            assert_eq!(updater_state(Some(&extra_endpoint)), UpdaterState::NotConfigured);
        }
        let mut unsigned_version = configured();
        unsigned_version["requireSignedVersion"] = json!(false);
        assert_eq!(updater_state(Some(&unsigned_version)), UpdaterState::NotConfigured);
        for key in ["dangerousInsecureTransportProtocol", "dangerousAcceptInvalidCerts", "dangerousAcceptInvalidHostnames", "allowDowngrades"] {
            let mut risky = configured();
            risky[key] = json!(true);
            assert_eq!(updater_state(Some(&risky)), UpdaterState::NotConfigured, "{key}");
        }
    }

    #[test]
    fn accepts_only_newer_stable_official_nsis_asset() {
        let ok = accept_candidate("0.1.5", "0.1.6", "windows-x86_64", &url("0.1.6"), TEST_SIGNATURE_B64.trim(), Some("Poprawki"), UpdateChannel::Latest);
        assert_eq!(ok, Some(WindowsUpdateCandidate { version: "0.1.6".into(), notes: Some("Poprawki".into()) }));
        assert!(accept_candidate("0.1.5", "0.1.6", "windows-x86_64-nsis", &url("0.1.6"), TEST_SIGNATURE_B64.trim(), None, UpdateChannel::Latest).is_some());
        // Downgrade, same version, pre-release.
        assert!(accept_candidate("0.1.5", "0.1.4", "windows-x86_64", &url("0.1.4"), TEST_SIGNATURE_B64.trim(), None, UpdateChannel::Latest).is_none());
        assert!(accept_candidate("0.1.5", "0.1.5", "windows-x86_64", &url("0.1.5"), TEST_SIGNATURE_B64.trim(), None, UpdateChannel::Latest).is_none());
        assert!(accept_candidate("0.1.5", "0.1.6-rc.1", "windows-x86_64", &url("0.1.6-rc.1"), TEST_SIGNATURE_B64.trim(), None, UpdateChannel::Latest).is_none());
        // Other platforms.
        assert!(accept_candidate("0.1.5", "0.1.6", "linux-x86_64", &url("0.1.6"), TEST_SIGNATURE_B64.trim(), None, UpdateChannel::Latest).is_none());
        assert!(accept_candidate("0.1.5", "0.1.6", "windows-aarch64", &url("0.1.6"), TEST_SIGNATURE_B64.trim(), None, UpdateChannel::Latest).is_none());
        // Missing or malformed signature.
        assert!(accept_candidate("0.1.5", "0.1.6", "windows-x86_64", &url("0.1.6"), "", None, UpdateChannel::Latest).is_none());
        assert!(accept_candidate("0.1.5", "0.1.6", "windows-x86_64", &url("0.1.6"), TEST_PUBKEY_B64.trim(), None, UpdateChannel::Latest).is_none());
        // Notes with control characters or too long.
        assert!(accept_candidate("0.1.5", "0.1.6", "windows-x86_64", &url("0.1.6"), TEST_SIGNATURE_B64.trim(), Some("a\u{1b}[2J"), UpdateChannel::Latest).is_none());
        let long = "x".repeat(MAX_NOTES_CHARS + 1);
        assert!(accept_candidate("0.1.5", "0.1.6", "windows-x86_64", &url("0.1.6"), TEST_SIGNATURE_B64.trim(), Some(&long), UpdateChannel::Latest).is_none());
    }

    #[test]
    fn download_url_is_pinned_to_matching_release_asset() {
        assert!(allowed_download_url(&url("0.1.6"), "0.1.6"));
        let mirror = format!("{MIRROR_PREFIX}0.1.6/{}", expected_asset_name("0.1.6"));
        assert!(allowed_download_url(&mirror, "0.1.6"));
        for bad in [mirror.replace("https", "http"), mirror.replace("0.1.6/", "0.1.5/"), format!("{mirror}?x=1"),
            mirror.replace("/releases/", "/qwen4-test/"), mirror.replace("sslip.io", "sslip.io.evil.example")] {
            assert!(!allowed_download_url(&bad, "0.1.6"), "{bad}");
        }
        let base = "https://github.com/MarVinPL/ai-chess-arena/releases/download";
        for bad in [
            format!("http://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-v0.1.6/{}", expected_asset_name("0.1.6")),
            format!("https://github.com:444/MarVinPL/ai-chess-arena/releases/download/worker-windows-v0.1.6/{}", expected_asset_name("0.1.6")),
            format!("https://evil.example/MarVinPL/ai-chess-arena/releases/download/worker-windows-v0.1.6/{}", expected_asset_name("0.1.6")),
            format!("https://user@github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-v0.1.6/{}", expected_asset_name("0.1.6")),
            format!("{base}/worker-windows-v0.1.5/{}", expected_asset_name("0.1.6")),
            format!("{base}/worker-v0.1.6/{}", expected_asset_name("0.1.6")),
            format!("{base}/worker-windows-v0.1.6/{}?x=1", expected_asset_name("0.1.6")),
            format!("{base}/worker-windows-v0.1.6/{}#f", expected_asset_name("0.1.6")),
            format!("{base}/worker-windows-v0.1.6/other.exe"),
            format!("https://github.com/someone/ai-chess-arena/releases/download/worker-windows-v0.1.6/{}", expected_asset_name("0.1.6")),
            "not a url".to_owned(),
        ] {
            assert!(!allowed_download_url(&bad, "0.1.6"), "{bad}");
        }
    }

    #[test]
    fn signature_fixture_verifies_with_test_key() {
        // Sanity check of the fixture pair with the same library the plugin uses.
        let decode = |b64: &str| String::from_utf8(base64::engine::general_purpose::STANDARD.decode(b64.trim()).unwrap()).unwrap();
        let key = minisign_verify::PublicKey::decode(&decode(TEST_PUBKEY_B64)).unwrap();
        let signature = minisign_verify::Signature::decode(&decode(TEST_SIGNATURE_B64)).unwrap();
        assert!(key.verify(b"issue-724 updater fixture\n", &signature, false).is_ok());
        assert!(key.verify(b"tampered\n", &signature, false).is_err());
        assert!(signature.trusted_comment().contains("version:0.1.6"));
    }

    #[test]
    fn install_requires_consent_for_the_exact_offered_version() {
        let offered = WindowsUpdateCandidate { version: "0.1.8".into(), notes: None };
        assert!(install_matches_consent(Some(&offered), "0.1.8"));
        for other in ["0.1.9", "0.1.7", "", "0.1.8 ", "v0.1.8", "0.1.8-rc.1"] {
            assert!(!install_matches_consent(Some(&offered), other), "{other}");
        }
        assert!(!install_matches_consent(None, "0.1.8"));
    }

    #[test]
    fn test_versions_parse_and_sort_below_their_stable_release() {
        let v = |raw| WorkerVersion::parse(raw).unwrap();
        assert!(v("0.1.17-test.3") > v("0.1.16"));
        assert!(v("0.1.17") > v("0.1.17-test.99"));
        assert!(v("0.1.17-test.10") > v("0.1.17-test.9"));
        assert!(v("0.1.17-test.1").is_test() && !v("0.1.17").is_test());
        for bad in ["0.1.17-test.", "0.1.17-test.01", "0.1.17-test.x", "0.1.17-rc.1", "0.1.17-test.1.2", "0.1.17-TEST.1", "v0.1.17-test.1"] {
            assert_eq!(WorkerVersion::parse(bad), None, "{bad}");
        }
    }

    #[test]
    fn channels_map_to_reviewed_feeds_and_gate_test_builds() {
        assert_eq!(UpdateChannel::from_gui("latest"), Some(UpdateChannel::Latest));
        assert_eq!(UpdateChannel::from_gui("pre-release"), Some(UpdateChannel::Nord));
        assert_eq!(UpdateChannel::from_gui("nord"), Some(UpdateChannel::Nord));
        assert_eq!(UpdateChannel::from_gui("https://evil.example/latest.json"), None);
        assert_eq!(UpdateChannel::Latest.endpoints(), [UPDATE_ENDPOINT, FALLBACK_ENDPOINT]);
        assert_eq!(UpdateChannel::Nord.endpoints(), [NORD_ENDPOINT]);
        assert!(NORD_ENDPOINT.ends_with("/worker-windows-nord/latest.json"));
        let sig = TEST_SIGNATURE_B64.trim();
        let t = "0.1.17-test.3";
        // Latest never offers a test build; Nord does.
        assert!(accept_candidate("0.1.16", t, "windows-x86_64", &url(t), sig, None, UpdateChannel::Latest).is_none());
        assert_eq!(accept_candidate("0.1.16", t, "windows-x86_64", &url(t), sig, None, UpdateChannel::Nord).map(|c| c.version), Some(t.to_owned()));
        // From a test build: the stable release of the same version is newer on both channels.
        assert!(accept_candidate(t, "0.1.17", "windows-x86_64", &url("0.1.17"), sig, None, UpdateChannel::Latest).is_some());
        assert!(accept_candidate(t, "0.1.17", "windows-x86_64", &url("0.1.17"), sig, None, UpdateChannel::Nord).is_some());
        // No downgrade from a test build to an older stable or test build.
        assert!(accept_candidate(t, "0.1.16", "windows-x86_64", &url("0.1.16"), sig, None, UpdateChannel::Latest).is_none());
        assert!(accept_candidate(t, "0.1.17-test.2", "windows-x86_64", &url("0.1.17-test.2"), sig, None, UpdateChannel::Nord).is_none());
        // The asset must belong to the same test release.
        assert!(accept_candidate("0.1.16", t, "windows-x86_64", &url("0.1.17"), sig, None, UpdateChannel::Nord).is_none());
        assert!(install_matches_consent(Some(&WindowsUpdateCandidate { version: t.into(), notes: None }), t));
    }
}
