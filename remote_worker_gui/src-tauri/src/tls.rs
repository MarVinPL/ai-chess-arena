//! reqwest 0.13 ships without a TLS provider (`rustls-no-provider`): every client is built
//! through here so the ring provider (used by reqwest 0.12 before) is installed first.
use std::sync::Once;

pub(crate) fn ensure_provider() {
    static INSTALL: Once = Once::new();
    INSTALL.call_once(|| {
        // Err means another provider is already installed; either is acceptable.
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
}

pub(crate) fn client_builder() -> reqwest::ClientBuilder {
    ensure_provider();
    reqwest::Client::builder()
}
